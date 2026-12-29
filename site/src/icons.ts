import {
    ArrowDown, ArrowLeft, ArrowRight, ArrowUpRight, BookOpen, Check, ChevronRight,
    CodeXml, Copy, createElement, Download, Eye, File, FileBraces, FileCode,
    FileText, Folder, FolderOpen, ListTree, Plus, SlidersHorizontal, type IconNode
} from "lucide";

export function icon(node: IconNode, name = "") {
    return createElement(node, {
        "aria-hidden": "true", class: "icon " + name, "stroke-width": "1.8"
    });
}

export function decorateControls() {
    const arrows = {down: ArrowDown, right: ArrowRight, download: Download};
    for (const link of document.querySelectorAll<HTMLElement>("[data-icon]")) {
        const node = arrows[link.dataset.icon as keyof typeof arrows];
        if (node) link.append(icon(node));
    }
    document.getElementById("profiles-link")!.prepend(icon(Plus));
    for (const button of document.querySelectorAll(".copy")) button.prepend(icon(Copy));
}

export function decorateFolder(summary: HTMLElement) {
    summary.prepend(icon(ChevronRight, "chevron"), icon(Folder, "closed"), icon(FolderOpen, "opened"));
}

export function decorateFile(link: HTMLElement, name: string) {
    const type = name.endsWith(".md") ? FileText : name.endsWith(".json") ? FileBraces :
        /\.(py|sh|js|ts)$/.test(name) ? FileCode : File;
    link.prepend(icon(type));
}

export {ArrowLeft, ArrowRight, ArrowUpRight, BookOpen, Check, ChevronRight, CodeXml, Copy, Download, Eye,
    ListTree, SlidersHorizontal};
