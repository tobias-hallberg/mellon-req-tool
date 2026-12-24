#!/bin/bash
# Setup script for a Claude Code cloud environment (claude.ai/code).
#
# Runs as root on Ubuntu 24.04 before the session starts. Paste this file's contents
# into the environment's setup script. It installs what the tests and Mellon's own
# specification work need beyond the image:
#   - the Qt runtime libraries for the offscreen GUI tests (as CI installs them),
#   - Python 3.12,
#   - the released Mellon, at /opt/mellon-release/bin, for editing Mellon's own documents
#     (docs/specification.md: never with the development build; tools/spec/released.py
#     finds it there).
# The development environment itself is `uv sync --all-groups` in mellon/, which the
# session runs (CLAUDE.md). Safe to run again.
set -euo pipefail

MELLON_REPO="https://github.com/tobias-hallberg/mellon-req-tool"
MELLON_RELEASE="v0.5.2"

echo "==> Qt runtime libraries"
apt-get update -q
apt-get install -y -q --no-install-recommends \
  libegl1 libgl1 libxkbcommon0 libxkbcommon-x11-0 libxcb-cursor0 libfontconfig1 libdbus-1-3

echo "==> Python 3.12"
uv python install 3.12

echo "==> Released Mellon (${MELLON_RELEASE})"
# Installed already, but another release (a container image kept from before
# MELLON_RELEASE moved): install the pinned one over it.
if [ "$(/opt/mellon-release/bin/mellon-mcp --version 2>/dev/null)" != "mellon-mcp ${MELLON_RELEASE#v}" ]; then
  UV_TOOL_DIR=/opt/mellon-release/tools UV_TOOL_BIN_DIR=/opt/mellon-release/bin \
    uv tool install --force --python 3.12 \
    "mellon @ git+${MELLON_REPO}@${MELLON_RELEASE}#subdirectory=mellon"
fi
/opt/mellon-release/bin/mellon-mcp --version
