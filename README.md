# ShipReceipt

核对一个 Git 发布的五项事实：本地工作区、远端 `main`、标签最终指向的提交、目标 SHA 的工作流结果、指定发布附件的实际字节。每一项都有独立结论、依据和下一步。**离线运行只需 Python 3.9+。** [中文图文入门](QUICKSTART.zh-CN.html)

ShipReceipt checks one intended commit across the Git worktree, remote main, tag, GitHub Actions workflow and named release assets. Save an HTML receipt for people and a JSON receipt for tools. Source and release zipapp have no third-party Python dependencies.

## Run the example / 运行示例

In the source checkout:

```sh
python3 -m shipreceipt demo --out first-receipt
python3 -m shipreceipt check --evidence first-receipt/evidence.json --out second-receipt --summary-md summary.md --strict-fields
```

Or download the single-file Python application from [Releases](https://github.com/cobalt-otter/ship-receipt/releases) and run it from any directory:

```sh
python3 shipreceipt-1.0.0.pyz demo --out first-receipt
```

On Windows use `py -3` in place of `python3`. Open `first-receipt/receipt.html`. The bundled paper-boat sample is wholly synthetic and should give five passes. Try changing one character in `first-receipt/downloaded.txt`, then replay the evidence:

```sh
python3 -m shipreceipt check --evidence first-receipt/evidence.json --out second-receipt
```

附件行将显示 **DRIFT**。选择一个新的输出目录，保留上一份回执。每次运行都会写入 `receipt.html` 和 `receipt.json`；`demo` 与 `collect` 还会保存可离线重跑的证据包。

## Collect one release / 核对真实发布

With Git and an installed, already authenticated GitHub CLI, supply the intended full commit SHA, tag, workflow filename, local worktree and expected build file. Replace these synthetic values with your own. Repeat `--asset` for additional files.

```sh
python3 -m shipreceipt collect --github example/project --target aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa --tag v1.0.0 --workflow ci.yml --repo . --asset dist/package.zip --out ../release-evidence
```

The collector uses GitHub.com GET endpoints for the commit, main, tag objects, workflow runs, release and selected asset IDs. A local file's basename selects the release asset. The collector downloads its bytes and keeps a separate copy of the expected file. Unavailable permissions, partial responses or missing downloads appear in the receipt. The `--repo` option also works with `check` and replaces the supplied local observation. Use a trusted checkout and put output outside it when inspecting Git status.

| Check | What a pass establishes |
| --- | --- |
| Local | Git reports a clean worktree at the target commit and tree. |
| Main | Both remote commit and tree equal the target. Distinct commits with identical trees have relation `same_tree` and show drift. |
| Tag | The named lightweight or annotated tag peels to the target commit. |
| CI | The latest supplied run and attempt of the selected workflow for that exact SHA completed successfully. |
| Assets | Selected release asset IDs have independently measured bytes and SHA-256 matching the expected files and published metadata. |

**PASS** means all five checks match. **DRIFT** means at least one observed contradiction. **UNKNOWN** means required evidence is unavailable and no observed check shows drift. Exit codes are `0` for all-pass, `1` for an actionable receipt, and `2` for command, input or output errors. Offline replay compares the supplied observations. Its trust depends on who collected them. Signature verification and build provenance require separate evidence.

## Evidence and development

The [v1 evidence guide](docs/evidence.md) describes the format, read APIs and limits. The complete [synthetic fixture](shipreceipt/example/evidence.json) ships with two small byte files. Outputs are deterministic for unchanged saved inputs. Live collections include a collection timestamp. Sharing the HTML or JSON receipt does not require sharing raw asset bytes.

```sh
python3 -m unittest discover -s tests -v
python3 tools/build.py shipreceipt-1.0.0.pyz
```

On one Apple Silicon Mac with Python 3.9.6, five separate zipapp processes ran the 38-byte bundled demo in 43.2–45.2 ms each (median 43.6 ms), including JSON and HTML output. The sample was already in the filesystem cache. No network or API charge was involved.

The suite runs offline using generated repositories, byte files and simulated GitHub responses. The CI workflow runs the suite and the packaged demo on Ubuntu, macOS and Windows. View actual outcomes in [GitHub Actions](https://github.com/cobalt-otter/ship-receipt/actions/workflows/ci.yml).

[MITNC-1.0](LICENSE) · [Dependency notices](NOTICE.md) · [Changelog](CHANGELOG.md)

本分支中本项目有权授权的原创材料使用 [MITNC-1.0](LICENSE)。已发布的旧版、第三方组件和单独标注许可的快照，均保留各自的原许可。
