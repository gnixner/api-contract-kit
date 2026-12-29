"""HTML rendering for a read-only registry. No access to the registry volume."""
from html import escape
import json
from pathlib import Path
import re
from urllib.parse import parse_qsl, urlencode

DIST = Path(__file__).resolve().parent / "dist"


def html_data(value):
    return escape(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def detail(data):
    core = data["core"]
    content = "" if core else '<a href="profiles/">← Profile 索引</a>'
    if "replacement" in data:
        target = escape(data["replacement"])
        return content + f'<p><a href="profiles/{target}/">已迁移至 {target}</a></p>'
    if not data["package"]:
        title = "此配置已删除" if data["deleted"] else "暂无可用版本" if data["unavailable"] else "未找到配置"
        return content + f"<h1>{title}</h1>"
    if not core:
        content += f'<h1>{escape(data["package"]["name"])}</h1>'
    if core and not data["browsing"]:
        links = "".join(f'<a href="core/?doc={file}">{label}</a>' for file, label in (
            ("docs/usage.md", "使用指南"), ("docs/installation.md", "安装说明"),
            ("docs/prompts.md", "任务提示词"), ("SKILL.md", "SKILL.md")))
        content += f'<nav class="guide-nav">{links}</nav>'
    return content + (f'<pre id="guide-source" data-name="{escape(data["name"])}" '
                      f'data-listing="{html_data(data["listing"])}">{escape(data["text"])}</pre>')


def render(data, prefix):
    template = (DIST / "index.html").read_text(encoding="utf8")
    section = data["section"]
    if section == "directory":
        cards = []
        for item in data["cards"]:
            pid, title = escape(item["id"]), escape(item["name"])
            status = " · 已停更" if item["status"] == "deprecated" else ""
            cards.append(f'<article><a href="profiles/{pid}/">{title}</a>'
                         f'<p>{pid} · {escape(item["latest"])}{status}</p></article>')
        template = template.replace("<!--directory-->", "".join(cards) or "<p>暂无项目配置</p>")
    elif section == "detail":
        template = template.replace("<!--detail-->", detail(data))
    template = template.replace(f'id="{section}" hidden', f'id="{section}"')
    if data["package"]:
        template = template.replace("<main>", f'<main data-package="{html_data(data["package"])}">', 1)
    return template.replace('base href="/"', f'base href="{escape(prefix)}"').encode()


def serve(path, query, prefix, read):
    if not path or path == "index.html" or re.fullmatch(
            r"(?:core|profiles(?:/[a-z0-9]+(?:-[a-z0-9]+)*)?)/?", path):
        params = [("route", path)] + [(key, value) for key, value in parse_qsl(query)
                                      if key in ("version", "view", "doc", "file")]
        raw, _ = read("api/v1/page-data", urlencode(params))
        return render(json.loads(raw), prefix), "text/html; charset=utf-8"
    if path in ("geist-license.txt", "third-party-licenses.txt") or re.fullmatch(
            r"assets/[a-zA-Z0-9_-]+\.(?:js|css|woff2)", path):
        file = DIST / path
        if file.is_file() and not file.is_symlink():
            kinds = {".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
                     ".woff2": "font/woff2", ".txt": "text/plain; charset=utf-8"}
            return file.read_bytes(), kinds[file.suffix]
    return None
