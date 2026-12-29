import {Check, ChevronRight, icon} from "./icons";

export function picker(id: string, title: string, values: string[], format: (value: string) => string,
                       choose: (value: string) => void) {
    const element = document.createElement("div");
    element.className = "picker";
    element.id = id + "-picker";
    const trigger = document.createElement("button");
    trigger.type = "button";
    trigger.setAttribute("aria-haspopup", "listbox");
    trigger.setAttribute("aria-expanded", "false");
    trigger.setAttribute("aria-controls", id + "-list");
    const label = document.createElement("span");
    trigger.append(label, icon(ChevronRight, "chevron"));

    const list = document.createElement("div");
    list.id = id + "-list";
    list.hidden = true;
    list.setAttribute("role", "listbox");
    list.setAttribute("aria-label", title);
    element.append(trigger, list);

    function close(restoreFocus = false) {
        list.hidden = true;
        trigger.setAttribute("aria-expanded", "false");
        if (restoreFocus) trigger.focus({preventScroll: true});
    }

    const options = values.map(value => {
        const option = document.createElement("button");
        option.type = "button";
        option.setAttribute("role", "option");
        option.tabIndex = -1;
        option.append(format(value), icon(Check));
        option.onclick = () => {
            close(true);
            choose(value);
        };
        list.append(option);
        return option;
    });
    let selected = 0;

    function open() {
        const rect = trigger.getBoundingClientRect();
        const below = window.innerHeight - rect.bottom - 16;
        const above = rect.top - 16;
        const flip = below < 180 && above > below;
        list.classList.toggle("above", flip);
        list.style.maxHeight = Math.min(320, flip ? above : below) + "px";
        list.hidden = false;
        trigger.setAttribute("aria-expanded", "true");
        options[selected].focus();
    }

    trigger.onclick = () => list.hidden ? open() : close(true);
    trigger.onkeydown = event => {
        if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
        event.preventDefault();
        open();
    };
    list.onkeydown = event => {
        const index = options.indexOf(document.activeElement as HTMLButtonElement);
        const next = {
            ArrowDown: Math.min(index + 1, options.length - 1),
            ArrowUp: Math.max(index - 1, 0),
            Home: 0,
            End: options.length - 1
        }[event.key];
        if (next === undefined) return;
        event.preventDefault();
        options[next].focus();
    };
    element.onkeydown = event => {
        if (event.key === "Escape" && !list.hidden) {
            event.preventDefault();
            close(true);
        }
    };
    element.addEventListener("focusout", event => {
        if (!(event.relatedTarget instanceof Node) || !element.contains(event.relatedTarget)) close();
    });
    document.addEventListener("pointerdown", event => {
        if (!list.hidden && !element.contains(event.target as Node)) close();
    });

    return {
        element,
        setValue(value: string) {
            close();
            selected = Math.max(0, values.indexOf(value));
            label.textContent = format(values[selected]);
            trigger.setAttribute("aria-label", title + "，当前 " + label.textContent);
            options.forEach((option, index) => option.setAttribute("aria-selected", String(index === selected)));
        }
    };
}
