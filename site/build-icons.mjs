import {defineConfig} from "vite";
import {
    ArrowDown, ArrowLeft, ArrowRight, ArrowUpRight, ChevronRight, CodeXml, Copy, Download, Eye,
    Plus, SlidersHorizontal
} from "lucide";

// Only the initial controls need to be available to the Python renderer.
const initial = {ArrowDown, ArrowLeft, ArrowRight, ArrowUpRight, ChevronRight, CodeXml, Copy,
    Download, Eye, Plus, SlidersHorizontal};

function svg(name, nodes) {
    const classes = name === "ChevronRight" ? "icon chevron" : "icon";
    const shapes = nodes.map(([tag, attributes]) => {
        const attrs = Object.entries(attributes).map(([key, value]) => `${key}="${value}"`).join(" ");
        return `<${tag} ${attrs}/>`;
    }).join("");
    return `<svg class="${classes}" aria-hidden="true" width="17" height="17" viewBox="0 0 24 24" fill="none" ` +
        `stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${shapes}</svg>`;
}

export default defineConfig({
    plugins: [{
        name: "initial-icons",
        generateBundle() {
            const icons = Object.fromEntries(Object.entries(initial).map(([name, nodes]) => [name, svg(name, nodes)]));
            this.emitFile({type: "asset", fileName: "initial-icons.json", source: JSON.stringify(icons)});
        }
    }]
});
