import hljs from "highlight.js/lib/core";
import bash from "highlight.js/lib/languages/bash";
import javascript from "highlight.js/lib/languages/javascript";
import json from "highlight.js/lib/languages/json";
import python from "highlight.js/lib/languages/python";
import typescript from "highlight.js/lib/languages/typescript";

for (const [name, grammar] of Object.entries({bash, javascript, json, python, typescript})) {
    hljs.registerLanguage(name, grammar);
}

export function highlight(page: HTMLElement, filename: string) {
    const blocks = page.querySelectorAll<HTMLElement>(".source, pre code[class]");
    // Bound the total work per document, including Markdown with many fences.
    let remaining = 96 * 1024;
    for (const block of blocks) {
        const language = block.classList.contains("source")
            ? filename.split(".").pop()!
            : block.className.match(/\blanguage-([\w-]+)/)?.[1];
        if (!language || !hljs.getLanguage(language)) continue;
        const text = block.textContent || "";
        if (text.length > remaining) continue;
        remaining -= text.length;
        const result = hljs.highlight(text, {language, ignoreIllegals: true});
        block.innerHTML = result.value;
        block.classList.add("hljs");
    }
}
