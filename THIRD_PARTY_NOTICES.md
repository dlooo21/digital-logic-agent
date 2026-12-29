# Third-Party Licenses

`digital-logic-agent` uses the **MIT License** (`LICENSE`).
The core workbench (`app.py`, `chips.py`, `simulator.py`, `logic_verifier.py`, `comb_synth.py`, `seq_synth.py`, `netlist_analysis.py`, `structural_verilog.py`, `verilog_cross_sim.py`, `svg_renderer.py`, `prompts.py`, `user_store.py`, `runtime_config.py`) depends only on the Python 3.12 standard library and vanilla HTML/CSS/JS.

Desktop packaging and optional external tools use the following third-party projects:

| Component | Project | License | Notes |
| :--- | :--- | :--- | :--- |
| **Strata** | [Niko1221/Strata](https://github.com/Niko1221/Strata) | MIT | Optional local inference engine |
| **Qwen4-35B-A3B** | Upstream Qwen4 / Strata release | Apache-2.0 | Model weights (~22.5 GB) are not stored in this repo |
| **pywebview** | [r0x0r/pywebview](https://github.com/r0x0r/pywebview) | BSD-3-Clause | Native Windows WebView2 / macOS WKWebView host |
| **PyInstaller** | [pyinstaller/pyinstaller](https://github.com/pyinstaller/pyinstaller) | GPL-2.0 with Bootloader Exception | Build tool for standalone desktop binaries |
| **Icarus Verilog** | [steveicarus/iverilog](https://github.com/steveicarus/iverilog) | GPL-2.0+ | Optional local simulator, auto-detected if installed |
