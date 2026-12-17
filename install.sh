#!/usr/bin/env bash
# zoom-agent installer for general Linux / agent VMs.
# Uses a dedicated venv (PEP 668-safe), installs Playwright Chromium,
# and writes a ~/.local/bin/zoom-agent wrapper.
set -euo pipefail
cd "$(dirname "$0")"
REPO="$PWD"
VENV="${ZOOM_AGENT_VENV:-$HOME/.zoom-agent/venv}"

python3 -m venv "$VENV"
"$VENV/bin/pip" install -q -r requirements.txt
"$VENV/bin/python" -m playwright install chromium

chmod +x zoom_agent.py
mkdir -p "$HOME/.local/bin"
cat > "$HOME/.local/bin/zoom-agent" <<EOF
#!/usr/bin/env bash
exec "$VENV/bin/python" "$REPO/zoom_agent.py" "\$@"
EOF
chmod +x "$HOME/.local/bin/zoom-agent"

echo "installed: $HOME/.local/bin/zoom-agent (venv: $VENV)"
"$HOME/.local/bin/zoom-agent" --version
"$HOME/.local/bin/zoom-agent" doctor || true
echo
echo "next: zoom-agent login   # human signs in once (headed browser)"
echo "      zoom-agent test    # live test meeting"
echo "headless box: prefix browser commands with xvfb-run -a"
