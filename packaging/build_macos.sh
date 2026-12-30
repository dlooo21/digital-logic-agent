#!/usr/bin/env bash
# Build standalone macOS Desktop Application (DigitalLogicAgent.app + .dmg)
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO_ROOT"

PYTHON_BIN="${BUILD_PYTHON:-python3}"
"$PYTHON_BIN" -m PyInstaller \
  --noconfirm \
  --clean \
  --windowed \
  --onedir \
  --name "DigitalLogicAgent" \
  --osx-bundle-identifier "io.github.dlooo21.digitallogicagent" \
  --add-data "web/index.html:web" \
  --add-data "LICENSE:." \
  --add-data "THIRD_PARTY_NOTICES.md:." \
  --hidden-import "webview.platforms.cocoa" \
  --hidden-import "webview" \
  --hidden-import "chips" \
  --hidden-import "simulator" \
  --hidden-import "logic_verifier" \
  --hidden-import "comb_synth" \
  --hidden-import "msi_synth" \
  --hidden-import "selector_synth" \
  --hidden-import "seq_synth" \
  --hidden-import "netlist_analysis" \
  --hidden-import "structural_verilog" \
  --hidden-import "verilog_cross_sim" \
  --hidden-import "svg_renderer" \
  --hidden-import "prompts" \
  --hidden-import "user_store" \
  --hidden-import "runtime_config" \
  desktop_app.py

echo "[OK] Built macOS app bundle at $REPO_ROOT/dist/DigitalLogicAgent.app"
if command -v hdiutil >/dev/null 2>&1; then
  rm -f "$REPO_ROOT/dist/DigitalLogicAgent-macOS.dmg"
  for attempt in 1 2 3; do
    if hdiutil create -volname "DigitalLogicAgent" \
      -srcfolder "$REPO_ROOT/dist/DigitalLogicAgent.app" \
      -ov -format UDZO \
      "$REPO_ROOT/dist/DigitalLogicAgent-macOS.dmg"; then
      echo "[OK] Created DMG at $REPO_ROOT/dist/DigitalLogicAgent-macOS.dmg"
      break
    fi
    if [ "$attempt" -eq 3 ]; then
      exit 1
    fi
    sleep 2
  done
fi
