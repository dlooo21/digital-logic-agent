# Third-Party Notices & Redistribution Boundaries

`digital-logic-agent` itself is licensed under the **MIT License** (see `LICENSE`).
The core EDA engine (`chips.py`, `simulator.py`, `logic_verifier.py`, `comb_synth.py`, `seq_synth.py`, `svg_renderer.py`, `app.py`, `runtime_config.py`) uses **only the Python 3.12 standard library** and vanilla HTML/CSS/ES6 JavaScript.

When packaged as a desktop application or paired with optional local inference / simulation engines, the following third-party licenses apply:

| Component | Upstream Project | License | Distribution Note |
| :--- | :--- | :--- | :--- |
| **Strata Inference Engine** | [Niko1221/Strata](https://github.com/Niko1221/Strata) (tested `v0.2.42`) | MIT | Optional local inference runtime; retain upstream MIT copyright notice when bundled in the Complete Edition. |
| **Qwen4-35B-A3B Compact Weights** | Official Strata / Qwen4 release | Apache-2.0 | Model weights (~22.5 GB) are NOT stored in this Git repository. Obtain official weights from upstream repositories and comply with Apache-2.0 `LICENSE` & `NOTICE` terms. |
| **pywebview** | [r0x0r/pywebview](https://github.com/r0x0r/pywebview) | BSD-3-Clause | Used by `desktop_app.py` to host the offline UI inside native Windows WebView2 / macOS WKWebView. |
| **PyInstaller** | [pyinstaller/pyinstaller](https://github.com/pyinstaller/pyinstaller) | GPL-2.0 with Bootloader Exception | Used as a build tool to package standalone desktop executables; the bootloader exception permits MIT distribution of bundled applications. |
| **Icarus Verilog** (Optional) | [steveicarus/iverilog](https://github.com/steveicarus/iverilog) | GPL-2.0+ | Optional external event simulator auto-detected on user machine. Not bundled into the default MIT source repo; if distributed as binaries, follow GPL source-offer obligations. |
| **ModelSim** (Optional) | Commercial EDA tool | Proprietary | Never bundled or redistributed; auto-detected only if installed by the user. |
