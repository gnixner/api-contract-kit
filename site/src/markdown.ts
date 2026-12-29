import MarkdownIt from "markdown-it";

const markdown = new MarkdownIt({ html: false, linkify: false, breaks: true });
// Uploaded documents can describe images but must not trigger remote requests.
markdown.renderer.rules.image = (tokens, index) => markdown.utils.escapeHtml(tokens[index].content);
markdown.renderer.rules.table_open = () => '<div class="table-wrap"><table>';
markdown.renderer.rules.table_close = () => "</table></div>";

function connectLink(anchor: HTMLAnchorElement, filename: string, files: string[],
                     fileUrl: (name: string) => string) {
    const [path, fragment] = (anchor.getAttribute("href") || "").split("#");
    if (path && !/^(?:\.\.?\/)?[A-Za-z0-9_.-]+(?:\/[A-Za-z0-9_.-]+)*$/.test(path)) {
        anchor.replaceWith(...anchor.childNodes);
        return;
    }
    const resolved = new URL(path, "https://package.invalid/" + filename);
    const name = resolved.pathname.slice(1);
    if (resolved.origin !== "https://package.invalid" || !files.includes(name)) {
        anchor.replaceWith(...anchor.childNodes);
        return;
    }
    anchor.href = fileUrl(name) + (fragment ? "#" + fragment : "");
}

// GFM splits table cells before parsing inline code. Preserve the site's
// existing support for unescaped pipes in code spans inside table rows.
function protectTableCode(text: string): string {
    const lines = text.split("\n");
    let fence = "";
    let table = false;
    for (let i = 0; i < lines.length; i++) {
        const line = lines[i];
        const marker = line.match(/^ {0,3}(`{3,}|~{3,})/)?.[1];
        if (marker && !fence) fence = marker;
        else if (fence && line.trim().startsWith(fence)) fence = "";
        if (fence || marker || !line.includes("|")) {
            table = false;
            continue;
        }
        if (!table) table = /^\s*\|?\s*:?-{3,}:?\s*\|/.test(lines[i + 1] || "");
        if (table) {
            lines[i] = line.replace(/`[^`]+`/g, code => code.replace(/(?<!\\)\|/g, "\\|"));
        }
    }
    return lines.join("\n");
}

export function renderMarkdown(text: string, filename: string, files: string[], fileUrl: (name: string) => string): DocumentFragment {
    let content = text.replace(/\r\n?/g, "\n");
    if (filename === "SKILL.md") content = content.replace(/^---\n[\s\S]*?\n---\n/, "");
    const template = document.createElement("template");
    template.innerHTML = markdown.render(protectTableCode(content));
    const result = template.content;
    for (const anchor of result.querySelectorAll("a")) connectLink(anchor, filename, files, fileUrl);
    for (const heading of result.querySelectorAll<HTMLElement>("h1,h2,h3,h4,h5,h6")) {
        heading.dataset.anchor = (heading.textContent || "").toLowerCase().trim()
            .replace(/[^\p{L}\p{N}\s_-]/gu, "").replace(/\s+/g, "-");
    }
    return result;
}
