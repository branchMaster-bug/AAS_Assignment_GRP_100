# Shared helpers for the .dev scripts (sourced, not run).
ensure_uv() {
  if ! command -v uv >/dev/null 2>&1; then
    echo "uv not found; installing it (https://docs.astral.sh/uv/)"
    curl -LsSf https://astral.sh/uv/install.sh | sh
    export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
  fi
  uv --version
}
