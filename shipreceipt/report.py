"""A portable, script-free rendering of the same facts as the JSON receipt."""
import html
import json

CSS = """
:root{font:16px/1.55 system-ui,sans-serif;color:#192e36;background:#f4f6f3}
*{box-sizing:border-box}body{margin:0;overflow-wrap:anywhere}main{max-width:58rem;margin:auto;padding:2rem 1.25rem 4rem}
header{border-top:5px solid #215653;padding:1.3rem 0}h1{font:600 2.6rem/1.15 Georgia,serif;margin:.2rem 0}
h2{font-size:1.1rem;margin:.2rem 0}p{margin:.5rem 0}.meta{color:#41555b;overflow-wrap:anywhere}
section{background:white;border:1px solid #ccd7d4;border-radius:.5rem;padding:1.1rem 1.3rem;margin:1rem 0}
.badge{font-size:.83rem;font-weight:700;padding:.12rem .48rem;border:1px solid;border-radius:.3rem}
.pass{color:#14573b;background:#edf8ee}.drift{color:#8b281e;background:#fff0e8}.unknown{color:#785212;background:#fff7d5}
summary{cursor:pointer;color:#214e56}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#eff4f2;padding:.85rem;font-size:.85rem}
footer{color:#42595b;border-top:1px solid #bacbc5;padding-top:1rem}
@media print{body{background:white}main{max-width:none;padding:0}section{break-inside:avoid}details{display:block}}
"""
LABELS = {"local": "Local Git worktree", "main": "Remote main", "tag": "Release tag",
          "ci": "Workflow run", "assets": "Published asset bytes"}


def canonical(obj):
    return json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n"


def render(report):
    esc = html.escape
    def badge(status):
        return '<span class="badge ' + esc(status) + '">' + esc(status.upper()) + '</span>'
    sections = []
    for check in report["checks"]:
        parts = ["<section><h2>", esc(LABELS[check["id"]]), " ", badge(check["status"]),
                 "</h2><p>", esc(check["summary"]), "</p>"]
        if check.get("next_action"):
            parts.extend(["<p><strong>Next action</strong> ", esc(check["next_action"]), "</p>"])
        parts.extend(["<details><summary>Evidence</summary><pre>", esc(canonical(check["proof"])),
                      "</pre></details></section>"])
        sections.append("".join(parts))
    time_html = ("<p>Collected · " + esc(report["collected_at"]) + "</p>") if "collected_at" in report else ""
    notes = report.get("collection_notes") or []
    note_html = "<ul>" + "".join("<li>" + esc(n) + "</li>" for n in notes) + "</ul>" if notes else ""
    return "".join(['<!doctype html><html lang="en"><meta charset="utf-8">',
                    '<meta name="viewport" content="width=device-width,initial-scale=1">',
                    '<title>ShipReceipt · Release evidence</title><style>', CSS, '</style><main>',
                    '<header><h1>ShipReceipt</h1><p>', badge(report["overall"]), ' &nbsp; ',
                    esc(report["repository"]), '</p><p class="meta">Target commit <code>',
                    esc(str((report.get("target") or {}).get("sha") or "unknown")),
                    '</code></p><p class="meta">Evidence source · ', esc(report["source"]),
                    '</p>', time_html, '</header>', *sections, note_html,
                    '<footer>ShipReceipt v1.0.0 · Snapshot of the evidence supplied for this run. ',
                    'Open receipt.json for machine-readable values.</footer></main></html>'])


def _summary_cell(value):
    text = str(value).replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return text.replace("\\", "\\\\").replace("|", "\\|").replace("`", "&#96;")


def render_summary(report):
    """Render a GitHub Step Summary Markdown table from a reconciled receipt."""
    lines = [
        f"# ShipReceipt · {_summary_cell(report['overall'].upper())}",
        "",
        f"- Repository: `{_summary_cell(report.get('repository', ''))}`",
        f"- Target: `{_summary_cell(report.get('target', {}).get('sha') or 'unknown')}`",
        "",
        "| Check | Status | Summary | Next action |",
        "| --- | --- | --- | --- |",
    ]
    for check in report["checks"]:
        lines.append("| " + " | ".join(_summary_cell(check[key]) for key in
                                       ("id", "status", "summary", "next_action")) + " |")
    return "\n".join(lines) + "\n"
