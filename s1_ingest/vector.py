# === s1_ingest --- Owner: B --- contract v1 ===
"""Vector / document store: a TF-IDF index (scikit-learn) over modules, rubrics, JDs, PoC briefs and
non-sensitive ad-hoc documents. Offline, deterministic, no model download.

Choice and trade-off (Report section 8): TF-IDF is reproducible byte for byte and needs nothing but
scikit-learn; dense embeddings would match paraphrases better but need a model download and are not
bit-reproducible across machines. The retrieval function is behind search(), so embeddings can
replace it without touching the planner.
"""
from __future__ import annotations

import pickle
from dataclasses import dataclass

import pandas as pd
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import linear_kernel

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
    vec = TfidfVectorizer(stop_words="english", lowercase=True, sublinear_tf=True)
    matrix = vec.fit_transform([d["text"] for d in docs]) if docs else None
    vd = vector_dir(cfg)
    vd.mkdir(parents=True, exist_ok=True)
    with open(vd / "index.pkl", "wb") as fh:
        pickle.dump({"vectorizer": vec, "matrix": matrix, "docs": docs}, fh, protocol=4)
    pd.DataFrame(docs)[["doc_id", "doc_type", "ref_id"]].to_csv(vd / "docs.csv", index=False, lineterminator="\n")
    by_type: dict[str, int] = {}
    for d in docs:
        by_type[d["doc_type"]] = by_type.get(d["doc_type"], 0) + 1
    return {"documents": len(docs), "by_type": dict(sorted(by_type.items())),
            "vocabulary": 0 if matrix is None else len(vec.vocabulary_)}


class VectorIndex:
    def __init__(self, cfg: dict):
        with open(vector_dir(cfg) / "index.pkl", "rb") as fh:
            blob = pickle.load(fh)
        self.vec, self.matrix, self.docs = blob["vectorizer"], blob["matrix"], blob["docs"]

    def search(self, query: str, doc_type: str, top_k: int, min_similarity: float) -> list[Hit]:
        if self.matrix is None:
            return []
        sims = linear_kernel(self.vec.transform([query]), self.matrix).ravel()
        hits = [Hit(d["doc_id"], d["doc_type"], d["ref_id"], round(float(s), 4))
                for d, s in zip(self.docs, sims) if d["doc_type"] == doc_type and s >= min_similarity]
        hits.sort(key=lambda h: (-h.score, h.doc_id))
        return hits[:top_k]
