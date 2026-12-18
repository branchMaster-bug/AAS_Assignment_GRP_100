# === s1_ingest --- Owner: B --- contract v1 ===
"""Vector / document store over modules, rubrics, JDs, PoC briefs and non-sensitive ad-hoc documents.

Two interchangeable backends behind one `search()` (config `vector.backend`):
  tfidf  sparse TF-IDF, cosine similarity. Default: deterministic and calibrated for the planner's 0.20 cut-off.
  lsa    dense embeddings: TF-IDF reduced by truncated SVD (latent semantic analysis), cosine similarity.
         Matches paraphrases and synonyms the alias list does not cover; still offline and deterministic.
A neural encoder (sentence-transformers, or a managed vector database) replaces `_embed` / `search` behind the
same interface; it is not installed here, so it is documented rather than claimed (docs/REPORT.md section 7).

Serialisation is pickle-free: `index.json` (documents, vocabulary, idf), `matrix.npz` (sparse TF-IDF) and, for
lsa, `embeddings.npz`. Loading an index can therefore never execute code, unlike `pickle.load`.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass

import numpy as np
import pandas as pd
import scipy.sparse as sp
from sklearn.decomposition import TruncatedSVD
from sklearn.feature_extraction.text import TfidfVectorizer

from common.stores import read_table, vector_dir

@dataclass
class Hit:
    doc_id: str
    doc_type: str
    ref_id: str
    score: float


def build_index(cfg: dict) -> dict:
    skills = read_table(cfg, "skills")
    names = {r.skill_id: (r["name"] + " " + r.aliases.replace("|", " ")) for _, r in skills.iterrows()}
    docs: list[dict] = []
    mods = read_table(cfg, "modules")
    msk = read_table(cfg, "module_skills")
    for _, m in mods.iterrows():
        skill_text = " ".join(names.get(s, s) for s in msk[msk.module_id == m.module_id].skill_id)
        docs.append({"doc_id": "module:" + m.module_id, "doc_type": "module", "ref_id": m.module_id,
                     "text": "%s. %s. %s" % (m.title, m.description, skill_text)})
    for _, r in read_table(cfg, "rubrics").iterrows():
        docs.append({"doc_id": "rubric:" + r.template_id, "doc_type": "rubric", "ref_id": r.template_id,
                     "text": "%s %s %s" % (r.task_type, r.task_template, r.criteria.replace("|", " "))})
    jd = read_table(cfg, "jd_skills")
    for (jid, ver), g in jd[jd.is_latest == 1].groupby(["jd_id", "version"]):
        docs.append({"doc_id": "jd:%s@v%d" % (jid, ver), "doc_type": "jd", "ref_id": "%s@v%d" % (jid, ver),
                     "text": g.role_title.iloc[0] + " " + " ".join(names.get(s, s) for s in g.skill_id)})
    for _, d in read_table(cfg, "documents").iterrows():
        if d.sensitivity:          # promotion-committee material is never indexed
            continue
        if d.doc_type in ("poc_brief", "kt_document", "meeting_notes"):
            docs.append({"doc_id": "doc:" + d.record_id, "doc_type": d.doc_type, "ref_id": d.record_id,
                         "text": d.text})
    docs.sort(key=lambda x: x["doc_id"])
    vcfg = cfg.get("vector", {}) or {}
    backend = vcfg.get("backend", "tfidf")
    vec = TfidfVectorizer(stop_words="english", lowercase=True, sublinear_tf=True)
    matrix = vec.fit_transform([d["text"] for d in docs]).tocsr() if docs else sp.csr_matrix((0, 0))
    vocab = {} if not docs else {t: int(i) for t, i in vec.vocabulary_.items()}
    idf = [] if not docs else [float(x) for x in vec.idf_]
    vd = vector_dir(cfg)
    vd.mkdir(parents=True, exist_ok=True)
    meta = {"backend": backend, "docs": docs, "vocabulary": vocab, "idf": idf, "format": "vector-index-v2"}
    sp.save_npz(vd / "matrix.npz", matrix)
    dims = 0
    if backend == "lsa" and docs:
        dims = max(1, min(int(vcfg.get("lsa_components", 8)), matrix.shape[0] - 1, matrix.shape[1] - 1))
        svd = TruncatedSVD(n_components=dims, algorithm="arpack", random_state=int(cfg.get("seed", 42)))
        emb = _unit_rows(svd.fit_transform(matrix))
        np.savez(vd / "embeddings.npz", embeddings=emb, components=svd.components_)
    (vd / "index.json").write_text(json.dumps(meta, sort_keys=True), encoding="utf-8", newline="\n")
    pd.DataFrame(docs)[["doc_id", "doc_type", "ref_id"]].to_csv(vd / "docs.csv", index=False, lineterminator="\n")
    by_type: dict[str, int] = {}
    for d in docs:
        by_type[d["doc_type"]] = by_type.get(d["doc_type"], 0) + 1
    return {"documents": len(docs), "by_type": dict(sorted(by_type.items())), "backend": backend,
            "vocabulary": len(vocab), "embedding_dims": dims}


def _unit_rows(a: np.ndarray) -> np.ndarray:
    n = np.linalg.norm(a, axis=1, keepdims=True)
    n[n == 0] = 1.0
    return a / n


class VectorIndex:
    def __init__(self, cfg: dict):
        vd = vector_dir(cfg)
        meta = json.loads((vd / "index.json").read_text(encoding="utf-8"))
        self.docs, self.vocab, self.idf = meta["docs"], meta["vocabulary"], np.array(meta["idf"], dtype=float)
        self.backend = meta["backend"]
        self.matrix = sp.load_npz(vd / "matrix.npz").tocsr()
        self._analyzer = TfidfVectorizer(stop_words="english", lowercase=True).build_analyzer()
        if self.backend == "lsa" and self.docs:
            z = np.load(vd / "embeddings.npz", allow_pickle=False)
            self.emb, self.components = z["embeddings"], z["components"]

    def _tfidf_query(self, text: str) -> np.ndarray:
        """Same weights as TfidfVectorizer(sublinear_tf=True): (1 + ln tf) * idf, L2-normalised."""
        q = np.zeros(len(self.vocab))
        counts: dict[int, int] = {}
        for tok in self._analyzer(text):
            j = self.vocab.get(tok)
            if j is not None:
                counts[j] = counts.get(j, 0) + 1
        for j, c in counts.items():
            q[j] = (1.0 + math.log(c)) * self.idf[j]
        n = np.linalg.norm(q)
        return q / n if n else q

    def similarities(self, query: str) -> np.ndarray:
        if not self.docs:
            return np.zeros(0)
        q = self._tfidf_query(query)
        if self.backend == "lsa":
            e = q @ self.components.T
            n = np.linalg.norm(e)
            return self.emb @ (e / n) if n else np.zeros(len(self.docs))
        return self.matrix @ q

    def search(self, query: str, doc_type: str, top_k: int, min_similarity: float) -> list[Hit]:
        if not self.docs:
            return []
        sims = self.similarities(query)
        hits = [Hit(d["doc_id"], d["doc_type"], d["ref_id"], round(float(s), 4))
                for d, s in zip(self.docs, sims) if d["doc_type"] == doc_type and s >= min_similarity]
        hits.sort(key=lambda h: (-h.score, h.doc_id))
        return hits[:top_k]
