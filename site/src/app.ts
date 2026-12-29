import "./style.css";
import {picker} from "./version-picker";
import {
    ArrowLeft, ArrowRight, ArrowUpRight, BookOpen, Check, ChevronRight, CodeXml, Copy, Download,
    Eye, ListTree, decorateFile, decorateFolder, icon
} from "./icons";

interface Release {
    url: string;
    sha256: string;
    compatibleCore?: string;
    name?: string;
    changes?: string[];
}

interface Package {
    latest: string;
    versions: Record<string, Release>;
}

interface Profile extends Package {
    id: string;
    name: string;
    author: string;
    maintainers?: string[];
    description: string;
    status: string;
    tags: string[];
    docs: Record<string, string>;
}

interface Catalog {
    profiles: Profile[];
    replacements: Record<string, { replacement: string }>;
    deleted: string[];
}

function byId<T extends HTMLElement = HTMLElement>(id: string): T {
    const node = document.getElementById(id);
    if (!node) throw new Error("Missing element: " + id);
    return node as T;
}

function add<K extends keyof HTMLElementTagNameMap>(
    parent: HTMLElement | DocumentFragment, tag: K, text = "", url?: string
): HTMLElementTagNameMap[K] {
    const element = document.createElement(tag);
    element.textContent = text;
    if (url && element instanceof HTMLAnchorElement) element.href = url;
    parent.append(element);
    return element;
}

async function getJson<T>(path: string): Promise<T> {
    const response = await fetch(path, {cache: "no-store"});
    if (!response.ok) throw new Error("读取失败");
    return response.json();
}

const route = location.pathname.slice(new URL(document.baseURI).pathname.length).replace(/\/$/, "");
const isHome = !route || route === "index.html";
const isDirectory = route === "profiles";
const core = isHome || route === "core";
const id = core ? "core" : route.split("/")[1];
const params = new URLSearchParams(location.search);
const filterNames = ["q", "tag", "compatible", "status"];
const filters = new URLSearchParams();
for (const key of filterNames) {
    const value = params.get(key);
    if (value) filters.set(key, value);
}
const detail = byId("detail");
const normalize = (value: string) => value.normalize("NFKC").toLowerCase();
const compareVersions = (a: string, b: string) => {
    const left = a.split(".").map(Number);
    const right = b.split(".").map(Number);
    return left[0] - right[0] || left[1] - right[1] || left[2] - right[2];
};

function withFilters(path: string) {
    return filters.size ? path + "?" + filters.toString() : path;
}

function profilePath(pid: string) {
    return withFilters("profiles/" + encodeURIComponent(pid) + "/");
}

function matchesVersion(expression: string | undefined, version: string) {
    if (!version) return true;
    const range = expression?.match(/^>=([0-9.]+) <([0-9.]+)$/);
    return !!range && compareVersions(version, range[1]) >= 0 && compareVersions(version, range[2]) < 0;
}

function plainText(text: string) {
    return text.replace(/!?\[([^\]]*)\]\([^\n)]*\)/g, "$1")
        .replace(/^[ \t]*#{1,6}\s+/gm, "").replace(/[`*~]/g, "").replace(/\s+/g, " ").trim();
}

function ownerName(item: Profile) {
    return item.author && item.author !== "历史发行" ? item.author : "未公开";
}

function summaryFor(item: Profile) {
    const lines = (item.docs["PROFILE.md"] || "").split(/\r?\n/);
    if (lines[2] === "## 特性" && lines[4]?.trim()) return lines[4].trim();
    // Older packages have no dedicated feature section.
    for (const line of lines) {
        if (!line.trim() || /^\s*(?:#|\[|---|\|)/.test(line)) continue;
        const text = plainText(line).replace(/^配置版本\s+[\d.]+，适配\s+api-contract-kit\s+[^。]+。?/, "").trim();
        if (text) return text.split("。加载同目录")[0].replace(/。?$/, "。");
    }
    return "查看适用范围和使用指南";
}

function matchExcerpt(text: string, query: string) {
    const position = normalize(text).indexOf(query);
    const start = Math.max(0, position - 26);
    const end = position + query.length + 54;
    return (start ? "…" : "") + plainText(text.slice(start, end)) + (end < text.length ? "…" : "");
}

function renderDirectory(catalog: Catalog, skill: Package) {
    const search = byId<HTMLInputElement>("search");
    const list = byId("results");
    const panel = byId("filter-options");
    const toggle = byId("filter-toggle");
    const reset = byId("reset");
    const status = [...byId("status").querySelectorAll("button")];
    const tags = [...new Set(catalog.profiles.flatMap(item => item.tags))].sort();
    const versions = Object.keys(skill.versions).sort(compareVersions).reverse();
    const tag = picker("tag", "标签", ["", ...tags], value => value || "全部标签",
        value => selectFilter("tag", value));
    const compatible = picker("compatible", "Skill 版本", ["", ...versions],
        value => value ? "Skill v" + value : "Skill 版本", value => selectFilter("compatible", value));
    panel.querySelectorAll(".initial-picker").forEach(element => element.remove());
    panel.prepend(tag.element, compatible.element);
    search.value = filters.get("q") || "";
    if (!status.some(button => button.dataset.status === filters.get("status"))) filters.delete("status");
    if (!tags.includes(filters.get("tag") || "")) filters.delete("tag");
    if (!versions.includes(filters.get("compatible") || "")) filters.delete("compatible");
    tag.setValue(filters.get("tag") || "");
    compatible.setValue(filters.get("compatible") || "");
    const indexed = catalog.profiles.map(item => ({
        item,
        summary: summaryFor(item),
        versions: Object.keys(item.versions).sort(compareVersions).reverse(),
        keywords: [item.id, item.name, ownerName(item), ...(item.maintainers || []), item.description, ...item.tags].map(normalize),
        docs: Object.entries(item.docs).map(([name, text]) => ({name, text, normalized: normalize(text)}))
    })).sort((a, b) => Number(a.item.status === "deprecated") - Number(b.item.status === "deprecated"));

    function selectFilter(key: string, value: string) {
        if (value) filters.set(key, value);
        else filters.delete(key);
        update();
    }

    const initialCards = new Map([...list.querySelectorAll<HTMLElement>("article[data-id]")]
        .map(card => [card.dataset.id!, card]));

    function update(initial = false) {
        history.replaceState(initial ? history.state : null, "", withFilters(location.pathname));
        const query = normalize(search.value.trim());
        const selectedTag = filters.get("tag");
        const selectedStatus = filters.get("status");
        const skillVersion = filters.get("compatible") || "";
        for (const button of status) {
            button.setAttribute("aria-pressed", String(button.dataset.status === (selectedStatus || "")));
        }
        const count = filters.size - Number(filters.has("q"));
        toggle.lastChild!.textContent = count ? "筛选 (" + count + ")" : "筛选";
        const cards: HTMLElement[] = [];
        for (const {item, summary, versions, keywords, docs} of indexed) {
            if ((selectedTag && !item.tags.includes(selectedTag)) ||
                (selectedStatus && item.status !== selectedStatus)) continue;
            const version = versions.find(value => matchesVersion(item.versions[value].compatibleCore, skillVersion));
            if (!version) continue;
            const metadataMatch = keywords.some(value => value.includes(query));
            const match = metadataMatch ? undefined : docs.find(doc => doc.name === "PROFILE.md" && doc.normalized.includes(query))
                ?? docs.find(doc => doc.normalized.includes(query));
            if (!metadataMatch && !match) continue;
            const release = item.versions[version];
            const card = initialCards.get(item.id) ?? document.createElement("article");
            card.dataset.id = item.id;
            const header = card.querySelector<HTMLElement>(".card-heading") ?? add(card, "div");
            header.className = "card-heading";
            const url = new URL(profilePath(item.id), document.baseURI);
            if (version !== item.latest) url.searchParams.set("version", version);
            const link = header.querySelector("a") ?? add(header, "a");
            link.href = url.href;
            const title = version === item.latest ? item.name : release.name || item.name;
            if (link.firstChild) link.firstChild.textContent = title;
            else link.append(title, icon(ArrowRight));
            link.addEventListener("click", () => {
                history.replaceState({card: item.id, top: card.getBoundingClientRect().top, scroll: window.scrollY}, "");
            });
            const state = header.querySelector("span") ?? add(header, "span");
            state.textContent = item.status === "deprecated" ? "已停更 · 仍可安装" : "正常发布";
            state.className = "badge " + item.status;
            card.querySelector(".card-foot")?.remove();
            add(card, "p", "拥有者 " + ownerName(item)).className = "meta";
            const excerpt = version === item.latest
                ? (match ? matchExcerpt(match.text, query) : summary)
                : (match ? "关键词匹配最新版本正文。请打开当前版本核对适用范围。" : "查看当前版本的适用范围和使用指南。");
            add(card, "p", excerpt).className = "excerpt";
            if (item.tags.length) {
                const row = add(card, "div");
                row.className = "tags";
                for (const value of item.tags) {
                    const button = add(row, "button", value);
                    button.setAttribute("aria-pressed", String(value === selectedTag));
                    button.onclick = () => {
                        const next = value === selectedTag ? "" : value;
                        tag.setValue(next);
                        selectFilter("tag", next);
                        if (toggle.offsetWidth) toggle.focus();
                        else tag.element.querySelector("button")!.focus();
                    };
                }
            }
            const foot = add(card, "div");
            foot.className = "card-foot";
            add(foot, "code", "Profile v" + version);
            const range = release.compatibleCore?.match(/^>=([0-9.]+) <([0-9.]+)$/);
            if (range) add(foot, "span", "Skill " + range[1] + " 起，低于 " + range[2]);
            cards.push(card);
        }
        if (cards.length !== list.children.length || cards.some((card, i) => card !== list.children[i])) {
            list.replaceChildren(...cards);
        }
        initialCards.clear();
        delete list.dataset.filtered;
        byId("state").textContent = list.children.length ? list.children.length + " 个 Profile" :
            indexed.length ? "没有符合当前条件的 Profile" : "暂无公开 Profile";
        reset.hidden = !filters.size;
    }

    toggle.onclick = () => {
        toggle.setAttribute("aria-expanded", String(toggle.getAttribute("aria-expanded") !== "true"));
    };
    for (const button of status) button.onclick = () => selectFilter("status", button.dataset.status!);
    search.oninput = () => selectFilter("q", search.value);
    reset.onclick = () => {
        for (const key of filterNames) filters.delete(key);
        search.value = "";
        tag.setValue("");
        compatible.setValue("");
        update();
        search.focus();
    };
    const controls = byId("filters");
    controls.hidden = !indexed.length;
    controls.inert = false;
    update(true);
    const position = history.state;
    if (position?.card) {
        const card = [...list.children].find(node => (node as HTMLElement).dataset.id === position.card);
        if (card) window.scrollBy(0, card.getBoundingClientRect().top - position.top);
        else window.scrollTo(0, position.scroll);
    }
}

async function loadDirectory(skill: Package) {
    const retry = byId("retry");
    const all = byId("all-profiles");
    retry.hidden = true;
    all.hidden = !filters.size;
    try {
        const catalog = await getJson<Catalog>("catalog.json");
        renderDirectory(catalog, skill);
        all.hidden = true;
    } catch {
        byId("state").textContent = filters.size ? "筛选未完成" : "暂时无法搜索，仍可浏览列表";
        retry.hidden = false;
        all.hidden = !filters.size;
        retry.onclick = () => void loadDirectory(skill);
    }
}

function packageUrl(version: string, files: boolean, name?: string) {
    const url = new URL(core ? "core/" : profilePath(id), document.baseURI);
    url.searchParams.set("version", version);
    if (files) url.searchParams.set("view", "files");
    if (name) url.searchParams.set(files ? "file" : "doc", name);
    return url.href;
}

function fileTree(parent: HTMLElement, files: string[], version: string) {
    const tree = new Map<string, HTMLElement>([["", parent]]);
    const byName = new Intl.Collator("en", {sensitivity: "base", numeric: true});
    const sorted = files.map(path => path.split("/")).sort((left, right) => {
        for (let i = 0; i < Math.min(left.length, right.length); i++) {
            const directoryFirst = Number(i < right.length - 1) - Number(i < left.length - 1);
            if (directoryFirst) return directoryFirst;
            const order = byName.compare(left[i], right[i]);
            if (order) return order;
            if (left[i] !== right[i]) return left[i] < right[i] ? -1 : 1;
        }
        return left.length - right.length;
    });
    for (const parts of sorted) {
        const path = parts.join("/");
        const name = parts.pop()!;
        let folder = "";
        for (const part of parts) {
            const nested = folder + part + "/";
            if (!tree.has(nested)) {
                const group = add(tree.get(folder)!, "details");
                decorateFolder(add(group, "summary", part));
                tree.set(nested, group);
            }
            folder = nested;
        }
        const link = add(tree.get(folder)!, "a", name, packageUrl(version, true, path));
        link.dataset.file = path;
        decorateFile(link, name);
    }
}

const guides = [
    ["docs/usage.md", "使用指南"], ["docs/installation.md", "安装与迁移"],
    ["docs/prompts.md", "任务提示词"], ["references/consumer.md", "前端协作"],
    ["references/documentation-rules.md", "服务端文档"], ["references/builder.md", "制作 Profile"],
    ["references/management.md", "版本管理"]
];

const profileGuides = [
    ["PROFILE.md", "适用范围"], ["contract-conventions.md", "契约约定"],
    ["consumer.md", "前端协作"], ["provider.md", "服务端协作"],
    ["evidence.md", "证据来源"], ["maintenance.md", "维护规则"], ["CHANGELOG.md", "修订记录"]
];

function setupReader(pkg: Package, profile?: Profile) {
    const title = profile?.name || "api-contract-kit Skill";
    const mainFile = core ? "SKILL.md" : "PROFILE.md";
    const mainGuide = core ? "docs/usage.md" : "PROFILE.md";
    const initial = document.getElementById("guide-source");
    const cache = new Map<string, string>();
    const lists = new Map<string, string[]>();
    if (initial?.dataset.name && initial.dataset.listing) {
        const listing = JSON.parse(initial.dataset.listing);
        lists.set(listing.version, listing.files);
        cache.set(listing.version + "/" + initial.dataset.name, initial.textContent || "");
    }
    const pages = new Map<string, HTMLElement>();
    const error = byId("error");
    const home = byId("home");
    const content = document.createElement("div");
    content.className = "workspace";
    const controls = document.createElement("div");
    controls.className = "release-controls";
    const selector = picker("version", "选择版本", Object.keys(pkg.versions).sort(compareVersions).reverse(),
        value => "v" + value, version => {
        void navigate(new URL(packageUrl(version, inFiles, activeName)), true);
    });
    selector.element.classList.add("version-picker");
    controls.append(selector.element);
    const download = add(controls, "a", "下载 ZIP");
    download.prepend(icon(Download));
    download.className = "download";
    let meta: HTMLElement | undefined;
    if (profile) {
        const back = add(content, "a", "Profiles", withFilters("profiles/"));
        back.className = "back";
        back.prepend(icon(ArrowLeft));
        const heading = add(content, "div");
        heading.className = "workspace-heading";
        add(heading, "h1", title);
        heading.append(controls);
        meta = add(content, "p");
        meta.className = "meta";
    }
    const row = add(content, "div");
    row.className = "tabs";
    const tabs = add(row, "nav");
    tabs.setAttribute("aria-label", core ? "Skill" : "Profile");
    if (core) add(tabs, "a", "特性", "./");
    const guide = add(tabs, "a", "使用指南");
    const fileTab = add(tabs, "a", "文件");
    if (core) row.append(controls);
    const layout = add(content, "div");
    layout.className = "reading-layout";
    const sidebar = add(layout, "details");
    sidebar.className = "sidebar";
    const narrow = matchMedia("(max-width: 760px)");
    sidebar.open = !narrow.matches;
    sidebar.ontoggle = () => {
        if (narrow.matches && sidebar.open) sidebar.scrollIntoView();
    };
    const summary = add(sidebar, "summary");
    summary.append(icon(ChevronRight, "chevron"), icon(ListTree));
    const summaryLabel = add(summary, "span");
    const guideNav = add(sidebar, "nav");
    const treeNav = add(sidebar, "nav");
    treeNav.className = "file-tree";
    const reader = add(layout, "section");
    reader.className = "reader";
    const bar = add(reader, "div");
    bar.className = "toolbar";
    const label = add(bar, "code");
    const preview = add(bar, "button", "预览");
    const raw = add(bar, "button", "源码");
    preview.prepend(icon(Eye));
    raw.prepend(icon(CodeXml));
    const openFile = add(bar, "a", "查看文件");
    openFile.append(icon(ArrowUpRight));
    history.scrollRestoration = "manual";

    let activeVersion = "";
    let activeName = "";
    let inFiles = false;
    let lastFile = mainFile;
    let lastGuide = mainGuide;
    let request = 0;
    let currentPage: HTMLElement | undefined;
    let homeScroll = 0;

    function setMode(showSource: boolean) {
        raw.setAttribute("aria-pressed", String(showSource));
        preview.setAttribute("aria-pressed", String(!showSource));
        if (currentPage) {
            currentPage.dataset.mode = showSource ? "source" : "preview";
            currentPage.querySelector<HTMLElement>(".markdown")!.hidden = showSource;
            currentPage.querySelector<HTMLElement>(".source")!.hidden = !showSource;
        }
    }
    preview.onclick = () => {
        currentPage?.classList.add("switched");
        setMode(false);
    };
    raw.onclick = () => {
        currentPage?.classList.add("switched");
        setMode(true);
    };

    async function buildPage(text: string, name: string, version: string, browsing: boolean, files: string[]) {
        const page = document.createElement("div");
        const formatted = add(page, "div");
        formatted.className = "markdown";
        const source = add(page, "pre", text);
        source.className = "source";
        if (name.endsWith(".md")) {
            const {renderMarkdown} = await import("./markdown");
            formatted.append(renderMarkdown(text, name, files, path => packageUrl(version, browsing, path)));
        }
        if (/\.(py|json|js|ts|sh)$/.test(name) || formatted.querySelector("pre code[class]")) {
            void import("./highlight").then(({highlight}) => highlight(page, name)).catch(() => {
                // Plain text is already visible if the optional grammar bundle fails.
            });
        }
        if (profile && !browsing && name === mainFile) {
            const box = add(page, "section");
            box.className = "onboarding";
            add(box, "h2", "在项目中使用");
            add(box, "p", "使用 api-contract-kit，先问我需要核对哪个模块、有哪些参与项目。" +
                "核对 " + profile.id + "@" + version + " 的版本和兼容性。若它代表当前项目，作为主 Profile；" +
                "若代表协作方，作为协作 Profile。其他配置按任务选择，主配置可以为空。" +
                "只读核对各方约定和实际调用，列出差异和待补充的材料。安装配置或修改绑定前请先征得我的同意。");
            const button = add(box, "button", "复制提示词");
            button.className = "copy";
            button.prepend(icon(Copy));
        }
        return page;
    }

    function buildNavigation(version: string, files: string[]) {
        guideNav.replaceChildren();
        treeNav.replaceChildren();
        fileTree(treeNav, files, version);
        for (const [path, label] of core ? guides : profileGuides) {
            if (!files.includes(path)) continue;
            const link = add(guideNav, "a", label, packageUrl(version, false, path));
            link.dataset.file = path;
            link.prepend(icon(BookOpen));
        }
    }

    function showReader(version: string, browsing: boolean, name: string, files: string[], page: HTMLElement) {
        if (activeVersion !== version) {
            buildNavigation(version, files);
            lastFile = mainFile;
            lastGuide = files.includes(mainGuide) ? mainGuide : mainFile;
        }
        if (currentPage !== page) {
            currentPage?.remove();
            reader.append(page);
            currentPage = page;
            label.textContent = name;
            raw.hidden = preview.hidden = !name.endsWith(".md");
            setMode(raw.hidden || page.dataset.mode === "source");
        }
        activeVersion = version;
        activeName = name;
        inFiles = browsing;
        if (browsing) lastFile = name;
        else lastGuide = name;
        selector.setValue(version);
        download.href = pkg.versions[version].url;
        if (profile && meta) {
            meta.textContent = ["拥有者 " + ownerName(profile),
                "维护者 " + (profile.maintainers?.join("、") || "未公开"),
                "Skill " + pkg.versions[version].compatibleCore,
                profile.status === "deprecated" ? "已停更，仍可安装" : ""].filter(Boolean).join(" · ");
        }
        guide.href = packageUrl(version, false, lastGuide);
        fileTab.href = packageUrl(version, true, lastFile);
        (browsing ? guide : fileTab).removeAttribute("aria-current");
        (browsing ? fileTab : guide).setAttribute("aria-current", "page");
        summaryLabel.textContent = browsing ? "文件目录" : "指南目录";
        guideNav.hidden = browsing;
        treeNav.hidden = !browsing;
        openFile.hidden = browsing;
        openFile.href = packageUrl(version, true, name);
        const nav = browsing ? treeNav : guideNav;
        for (const link of nav.querySelectorAll("a")) {
            if (link.dataset.file !== name) {
                link.removeAttribute("aria-current");
                continue;
            }
            link.setAttribute("aria-current", "page");
            for (let parent = link.parentElement; parent && parent !== nav; parent = parent.parentElement) {
                if (parent instanceof HTMLDetailsElement) parent.open = true;
            }
        }
        if (!content.isConnected) detail.replaceChildren(content);
        if (detail.hidden) {
            homeScroll = window.scrollY;
            home.hidden = true;
            detail.hidden = false;
        }
        if (narrow.matches) sidebar.open = false;
        document.title = title + " · " + (browsing ? "文件" : "使用指南");
    }

    function changeAddress(url: URL, push: boolean) {
        if (!push || url.href === location.href) return;
        history.replaceState({scroll: window.scrollY}, "", location.href);
        history.pushState(null, "", url);
    }

    async function navigate(url: URL, push: boolean) {
        const ticket = ++request;
        error.textContent = "";
        const path = url.pathname.slice(new URL(document.baseURI).pathname.length).replace(/\/$/, "");
        if (core && (!path || path === "index.html")) {
            changeAddress(url, push);
            if (!detail.hidden) {
                if (currentPage) currentPage.dataset.scroll = String(window.scrollY);
                detail.hidden = true;
                home.hidden = false;
                window.scrollTo(0, history.state?.scroll ?? homeScroll);
            }
            document.title = "api-contract-kit Skill · 接口需求与契约审查";
            return;
        }
        const version = url.searchParams.get("version") || pkg.latest;
        const browsing = url.searchParams.get("view") === "files";
        const endpoint = "api/v1/files/" + id + "/" + version;
        try {
            if (!lists.has(version)) {
                const listing = await getJson<{files: string[]}>(endpoint);
                lists.set(version, listing.files);
            }
            const files = lists.get(version)!;
            const key = browsing ? "file" : "doc";
            const defaultName = browsing || !files.includes(mainGuide) ? mainFile : mainGuide;
            let name = url.searchParams.get(key) || defaultName;
            if (!files.includes(name)) {
                name = defaultName;
                url.searchParams.delete(key);
            }
            const cacheKey = version + "/" + name;
            if (!cache.has(cacheKey)) {
                const data = await getJson<{text: string}>(endpoint + "?file=" + encodeURIComponent(name));
                cache.set(cacheKey, data.text);
            }
            if (ticket !== request) return;
            const pageKey = [version, browsing, name].join(":");
            let page = pages.get(pageKey);
            if (!page) {
                page = await buildPage(cache.get(cacheKey)!, name, version, browsing, files);
                if (ticket !== request) return;
                pages.set(pageKey, page);
            }
            const previous = detail.hidden ? undefined : currentPage;
            if (previous && page !== previous) page.classList.add("switched");
            if (previous) previous.dataset.scroll = String(window.scrollY);
            changeAddress(url, push);
            showReader(version, browsing, name, files, page);
            if (!push && history.state?.scroll !== undefined) {
                window.scrollTo(0, history.state.scroll);
            } else if (url.hash) {
                const anchor = [...reader.querySelectorAll<HTMLElement>("[data-anchor]")].find(
                    node => encodeURIComponent(node.dataset.anchor || "") === url.hash.slice(1));
                if (anchor) {
                    setMode(false);
                    anchor.scrollIntoView();
                }
            } else if (currentPage?.dataset.scroll !== undefined) {
                window.scrollTo(0, Number(currentPage.dataset.scroll));
            } else if (previous && reader.getBoundingClientRect().top < parseFloat(getComputedStyle(reader).scrollMarginTop)) {
                reader.scrollIntoView();
            } else {
                window.scrollTo(0, 0);
            }
        } catch {
            if (ticket !== request) return;
            if (!currentPage && initial) {
                initial.classList.add("show-source");
                error.textContent = "预览加载失败，已显示原文";
            } else {
                error.textContent = "文件读取失败，请重试";
            }
        }
    }
    document.addEventListener("click", event => {
        if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey ||
            event.shiftKey || event.altKey || !(event.target instanceof Element)) return;
        const link = event.target.closest("a");
        if (link?.closest(".initial-reader")) return;
        if (!link || link.target || link.hasAttribute("download")) return;
        const url = new URL(link.href);
        const path = url.pathname.slice(new URL(document.baseURI).pathname.length).replace(/\/$/, "");
        if (url.origin !== location.origin || (core ? path !== "core" && path !== "" : path !== route)) return;
        if (url.pathname === location.pathname && url.search === location.search && url.hash && !path) return;
        event.preventDefault();
        void navigate(url, true);
    });
    window.addEventListener("popstate", () => navigate(new URL(location.href), false));
    if (!isHome) void navigate(new URL(location.href), false);
}

async function load() {
    if (isHome && !["#start", "#tasks", "#growth"].includes(location.hash) && /^#[a-z0-9]+(?:-[a-z0-9]+)*$/.test(location.hash)) {
        const legacyId = location.hash.slice(1);
        location.replace(new URL(legacyId === "core" ? "core/" : profilePath(legacyId), document.baseURI));
        return;
    }
    byId((isHome || core ? "home" : "profiles") + "-link")
        .setAttribute("aria-current", "page");
    if (core) byId("registry-link").textContent = new URL("registry.json", document.baseURI).href;
    if (!core && !isHome) byId<HTMLAnchorElement>("profiles-link").href = withFilters("profiles/");
    try {
        const metadata = document.querySelector("main")!.dataset.package;
        if (!metadata) return;
        const skill: Package = JSON.parse(metadata);
        if (core) {
            if (isHome && location.hash === "#start") byId("start").scrollIntoView();
            setupReader(skill);
            return;
        }
        if (isDirectory) {
            history.scrollRestoration = "manual";
            document.title = "Profiles · api-contract-kit Skill";
            await loadDirectory(skill);
            return;
        }
        setupReader(skill, skill as Profile);
    } catch {
        byId("error").textContent = "部分功能暂时不可用，请刷新重试";
    }
}

const copyTimers = new WeakMap<HTMLButtonElement, number>();
document.addEventListener("click", async event => {
    if (!(event.target instanceof Element)) return;
    const button = event.target.closest<HTMLButtonElement>("button.copy");
    if (!button) return;
    const target = button.dataset.copy ? byId(button.dataset.copy) : button.previousElementSibling!;
    const label = button.dataset.label ??= button.textContent || "";
    button.setAttribute("aria-live", "polite");
    button.style.minWidth = button.getBoundingClientRect().width + "px";
    let copied = false;
    try {
        await navigator.clipboard.writeText(target.textContent || "");
        copied = true;
    } catch {
        window.getSelection()?.selectAllChildren(target);
    }
    clearTimeout(copyTimers.get(button));
    button.toggleAttribute("data-copied", copied);
    button.replaceChildren(icon(copied ? Check : Copy), copied ? "已复制" : "已选中，请手动复制");
    copyTimers.set(button, window.setTimeout(() => {
        button.removeAttribute("data-copied");
        button.replaceChildren(icon(Copy), label);
        button.style.minWidth = "";
    }, 2000));
});
load();
