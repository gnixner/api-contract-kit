"""HTML rendering for a read-only registry. No access to the registry volume."""
from html import escape
from functools import lru_cache
import json
from pathlib import Path
import re
from urllib.parse import parse_qsl, urlencode

DIST = Path(__file__).resolve().parent / "dist"


@lru_cache(maxsize=1)
def initial_icons():
    return json.loads((DIST / "initial-icons.json").read_bytes())


def html_data(value):
    return escape(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def detail(data, path, query):
    core = data["core"]
    icons = initial_icons()
    content = "" if core else f'<a class="back" href="profiles/">{icons["ArrowLeft"]}Profiles</a>'
    if "replacement" in data:
        target = escape(data["replacement"])
        return content + f'<p><a href="profiles/{target}/">已迁移至 {target}</a></p>'
    if not data["package"]:
        title = "此配置已删除" if data["deleted"] else "暂无可用版本" if data["unavailable"] else "未找到配置"
        return content + f"<h1>{title}</h1>"
    package = data["package"]
    version = data["listing"]["version"]
    release = package["versions"][version]
    browsing = data["browsing"]
    name = escape(data["name"])
    controls = (f'<div class="release-controls"><div class="picker version-picker">'
                f'<button disabled>v{escape(version)}{icons["ChevronRight"]}</button></div>'
                f'<a class="download" href="{escape(release["url"])}">{icons["Download"]}下载 ZIP</a></div>')
    if not core:
        author = package["author"]
        owner = author if author and author != "历史发行" else "未公开"
        maintainers = "、".join(package.get("maintainers", [])) or "未公开"
        meta = f'拥有者 {owner} · 维护者 {maintainers} · Skill {release["compatibleCore"]}'
        if package["status"] == "deprecated":
            meta += " · 已停更，仍可安装"
        content += (f'<div class="workspace-heading"><h1>{escape(package["name"])}</h1>{controls}</div>'
                    f'<p class="meta">{escape(meta)}</p>')
    page = "core/" if core else f'profiles/{package["id"]}/'
    guide = escape(page + "?" + urlencode({"version": version}))
    files = guide + "&amp;view=files"
    tabs = '<a href="./">特性</a>' if core else ""
    tabs += f'<a href="{guide}">使用指南</a><a href="{files}">文件</a>'
    content += f'<div class="tabs"><nav>{tabs}</nav>{controls if core else ""}</div>'
    label = "文件目录" if browsing else "指南目录"
    fallback = escape(path + ("?" + query if query else "") + "#guide-source")
    # The native link still exposes the original when the entry script is blocked.
    tools = ""
    if data["name"].endswith(".md"):
        tools = (f'<button disabled aria-pressed="true">{icons["Eye"]}预览</button>'
                 f'<a class="source-link" href="{fallback}">{icons["CodeXml"]}源码</a>')
    if not browsing:
        file_url = files + "&amp;file=" + escape(data["name"])
        tools += f'<a href="{file_url}">查看文件{icons["ArrowUpRight"]}</a>'
    links = ""
    if core and not browsing:
        for file, title in (("docs/usage.md", "使用指南"), ("docs/installation.md", "安装说明"),
                            ("docs/prompts.md", "任务提示词"), ("SKILL.md", "SKILL.md")):
            if file in data["listing"]["files"]:
                links += f'<a href="{guide}&amp;doc={file}">{title}</a>'
    source_class = "markdown-source" if data["name"].endswith(".md") else "source"
    return (f'<div class="workspace initial-reader">{content}<div class="reading-layout">'
            f'<div class="sidebar"><div class="sidebar-label">{label}</div><nav>{links}</nav></div>'
            f'<section class="reader"><div class="toolbar"><code>{name}</code>{tools}</div>'
            f'<pre id="guide-source" class="{source_class}" data-name="{name}" data-listing="{html_data(data["listing"])}">'
            f'{escape(data["text"])}</pre></section></div></div>')


def directory(template, data, query):
    arrow = initial_icons()["ArrowRight"]
    cards = []
    for item in data["cards"]:
        pid, title = escape(item["id"]), escape(item["name"])
        stopped = item["status"] == "deprecated"
        state = "已停更 · 仍可安装" if stopped else "正常发布"
        cards.append(f'<article data-id="{pid}"><div class="card-heading">'
                     f'<a href="profiles/{pid}/">{title}{arrow}</a>'
                     f'<span class="badge {"deprecated" if stopped else "active"}">{state}</span></div>'
                     f'<div class="card-foot"><code>Profile v{escape(item["latest"])}</code></div></article>')
    if cards:
        template = template.replace('id="filters" hidden', 'id="filters" inert')
    filters = {key: value for key, value in parse_qsl(query) if key in ("q", "tag", "status", "compatible")}
    state = f"{len(cards)} 个 Profile" if cards else "暂无公开 Profile"
    if filters and cards:
        template = template.replace('id="results"', 'id="results" data-filtered')
        template = template.replace('id="search"', f'id="search" value="{escape(filters.get("q", ""))}"')
        template = template.replace('id="all-profiles" href="profiles/" hidden', 'id="all-profiles" href="profiles/"')
        state = "正在筛选"
    return template.replace("<!--directory-->", "".join(cards)).replace("<!--count-->", state)


def resource_hints(data):
    # Use the current build's hashed assets. The homepage stays free of reader bundles.
    hints = []
    assets = DIST / "assets"
    for asset in sorted(assets.iterdir()):
        name = asset.name
        if re.fullmatch(r"geist-latin-wght-normal-[A-Za-z0-9_-]{8}\.woff2", name):
            hints.append(f'<link rel="preload" as="font" type="font/woff2" crossorigin href="assets/{name}">')
        elif data["section"] == "detail" and data["package"]:
            module = "markdown" if data["name"].endswith(".md") else "highlight"
            if re.fullmatch(rf"{module}-[A-Za-z0-9_-]{{8}}\.js", name):
                hints.append(f'<link rel="modulepreload" crossorigin href="./assets/{name}">')
    return "".join(hints)


def render(data, prefix, path="", query=""):
    template = (DIST / "index.html").read_text(encoding="utf8")
    # Expand only build-owned markers, before inserting any registry text.
    icons = initial_icons()
    template = re.sub(r"<!--icon:([A-Za-z]+)-->", lambda match: icons[match[1]], template)
    section = data["section"]
    template = template.replace("</head>", resource_hints(data) + "</head>", 1)
    if section == "home" or (section == "detail" and data["core"]):
        package = data["package"]
        version = package["latest"]
        release = package["versions"][version]
        template = template.replace('id="version"></span>', f'id="version">v{escape(version)}</span>')
        template = template.replace('id="release" hidden', 'id="release"')
        template = template.replace('id="download" data-icon="download">下载 api-contract-kit',
                                    f'id="download" data-icon="download" href="{escape(release["url"])}">'
                                    f'下载 api-contract-kit {escape(version)}')
        template = template.replace('id="sha256"></code>', f'id="sha256">{escape(release["sha256"])}</code>')
    if section == "directory":
        template = directory(template, data, query)
    elif section == "detail":
        template = template.replace("<!--detail-->", detail(data, path, query))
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
        return render(json.loads(raw), prefix, path, query), "text/html; charset=utf-8"
    if path in ("geist-license.txt", "third-party-licenses.txt") or re.fullmatch(
            r"assets/[a-zA-Z0-9_-]+\.(?:js|css|woff2)", path):
        file = DIST / path
        if file.is_file() and not file.is_symlink():
            kinds = {".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
                     ".woff2": "font/woff2", ".txt": "text/plain; charset=utf-8"}
            return file.read_bytes(), kinds[file.suffix]
    return None
