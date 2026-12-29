import {
    ArrowLeft, ArrowRight, ArrowUpRight, BookOpen, Check, ChevronRight,
    CodeXml, Copy, createElement, Download, Eye, File, FileBraces, FileCode,
    FileText, Folder, FolderOpen, ListTree, type IconNode
} from "lucide";

export function icon(node: IconNode, name = "") {
    return createElement(node, {
        "aria-hidden": "true", class: "icon " + name, "stroke-width": "1.8"
    });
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
    ListTree};
