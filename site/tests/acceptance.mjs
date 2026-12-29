// A disposable browser and a loopback registry supplied by test_author_guide.py.
import assert from "node:assert/strict";
import {spawn} from "node:child_process";
import {once} from "node:events";
import {mkdtemp, readFile, rm} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {setTimeout as delay} from "node:timers/promises";

const [base, id] = process.argv.slice(2);
assert.equal(new URL(base).hostname, "127.0.0.1");
const directory = await mkdtemp(join(tmpdir(), "ack-browser-"));
const browser = spawn(process.env.ACK_ACCEPTANCE_BROWSER, [
    "--headless", "--no-first-run", "--disable-background-networking",
    "--remote-debugging-port=0", "--user-data-dir=" + directory, "about:blank"
], {stdio: "ignore"});
let socket;
let sequence = 0;
const pending = new Map();
const errors = [];

async function until(check, label, timeout = 10000) {
    const deadline = Date.now() + timeout;
    while (Date.now() < deadline) {
        if (browser.exitCode !== null || browser.signalCode !== null) {
            throw new Error("浏览器提前退出：" + (browser.exitCode ?? browser.signalCode));
        }
        if (await check()) return;
        await delay(80);
    }
    throw new Error("等待超时：" + label);
}

function call(method, params = {}) {
    const id = ++sequence;
    return new Promise((resolve, reject) => {
        pending.set(id, {resolve, reject});
        socket.send(JSON.stringify({method, params, id}));
    });
}

async function evaluate(expression) {
    const result = await call("Runtime.evaluate", {expression, returnByValue: true});
    if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
    return result.result.value;
}

async function ready(expression) {
    await until(() => evaluate(expression), expression);
}

async function visit(path, selector) {
    const url = new URL(path, base).href;
    await call("Page.navigate", {url});
    await ready(`location.href === ${JSON.stringify(url)} && !!document.querySelector(${JSON.stringify(selector)})`);
}

async function resize(width) {
    await call("Emulation.setDeviceMetricsOverride", {width, height: 900, deviceScaleFactor: 1, mobile: false});
    await ready("innerWidth === " + width);
    assert(await evaluate("document.documentElement.scrollWidth <= innerWidth"), "横向溢出");
}

async function inspectFirstPaint() {
    await call("Network.enable");
    await call("Network.setCacheDisabled", {cacheDisabled: true});
    const slow = {offline: false, latency: 150, downloadThroughput: 1048576, uploadThroughput: 1048576};
    await call("Network.emulateNetworkConditions", slow);
    const observer = await call("Page.addScriptToEvaluateOnNewDocument", {source: `(() => {
        const frames = [];
        let cls = 0;
        new PerformanceObserver(list => {
            for (const entry of list.getEntries()) if (!entry.hadRecentInput) cls += entry.value;
        }).observe({type: "layout-shift", buffered: true});
        function visible(selector) {
            const node = document.querySelector(selector);
            return node && node.getBoundingClientRect().height && getComputedStyle(node).visibility !== "hidden" ? node : null;
        }
        function sample(time) {
            const card = visible("#results article");
            const bar = visible(".toolbar");
            const ready = visible("#results .meta") || visible(".markdown:not([hidden])");
            if (card || bar) {
                const controls = card ? ["#profiles-link", ".card-heading a",
                    visible("#filter-toggle") ? "#filter-toggle" : ".picker > button"] :
                    ["#profiles-link", ".version-picker > button", ".download", ".toolbar button", ".toolbar a"];
                const missing = controls.some(selector => !visible(selector + " .icon"));
                frames.push({time, top: (card || bar).getBoundingClientRect().top,
                    raw: !!visible("#guide-source") || !!visible(".source:not([hidden])"),
                    ready: !!ready, filters: !!visible("#filters"), missing});
            }
            requestAnimationFrame(sample);
        }
        requestAnimationFrame(sample);
        window.firstPaint = () => {
            const positions = frames.map(f => f.top);
            const paint = performance.getEntriesByName("first-contentful-paint")[0];
            return {fcp: Math.round(paint?.startTime || 0), ready: Math.round(frames.find(f => f.ready)?.time || 0),
                frames: frames.length, raw: frames.filter(f => f.raw).length, cls: Number(cls.toFixed(4)),
                shift: Math.max(...positions) - Math.min(...positions), filters: frames.every(f => f.filters),
                missingIcons: frames.filter(f => f.missing).length,
                requests: performance.getEntriesByType("resource").map(r => r.name)};
        };
    })()`});
    for (const width of [1280, 375]) {
        await resize(width);
        for (const path of ["profiles/", "profiles/" + id + "/", "core/"]) {
            const directory = path === "profiles/";
            await visit(path, directory ? "#results .meta" : ".markdown h1");
            await call("Runtime.evaluate", {expression: "document.fonts.ready", awaitPromise: true});
            await delay(180);
            const {requests, ...result} = await evaluate("window.firstPaint()");
            console.log("首屏", width, path, JSON.stringify({...result, requests: requests.length + 1}));
            assert(result.frames && result.ready && result.fcp, "缺少首屏采样");
            assert(result.shift <= 2 && result.cls <= 0.1, "首屏位置变化过大");
            assert.equal(result.raw, 0, "原文闪现");
            assert.equal(result.missingIcons, 0, "首屏图标延迟显示");
            if (directory) assert(result.filters, "卡片先于筛选区显示");
            else assert(!requests.some(name => /catalog\.json|api\/v1\/files\//.test(name)), "重复获取首屏内容");
        }
    }
    await call("Page.removeScriptToEvaluateOnNewDocument", {identifier: observer.identifier});
    await call("Network.emulateNetworkConditions", {offline: false, latency: 0, downloadThroughput: -1, uploadThroughput: -1});
    await call("Network.setCacheDisabled", {cacheDisabled: false});
}

async function inspectFailures() {
    await call("Network.setCacheDisabled", {cacheDisabled: true});
    await call("Network.setBlockedURLs", {urls: ["*catalog.json"]});
    await visit("profiles/", "#retry:not([hidden])");
    assert(await evaluate('!!document.querySelector("#results article a").offsetWidth'));
    await visit("profiles/?q=unknown", "#retry:not([hidden])");
    assert(await evaluate('!document.querySelector("#results article").offsetWidth && !!document.querySelector("#all-profiles").offsetWidth'));
    await call("Network.setBlockedURLs", {urls: []});
    await evaluate('document.querySelector("#retry").click()');
    await ready('document.querySelector("#state").textContent.includes("没有符合")');
    await evaluate('document.querySelector("#reset").click()');
    await ready('!!document.querySelector("#results .meta")');
    await call("Network.setBlockedURLs", {urls: ["*/assets/markdown-*.js"]});
    await visit("profiles/" + id + "/", "#guide-source.show-source");
    assert(await evaluate('!!document.querySelector("#guide-source").offsetHeight'));
    await call("Network.setBlockedURLs", {urls: ["*/assets/index-*.js"]});
    await visit("", "#home:not([hidden])");
    await ready('!!document.querySelector(".hero .copy .icon")?.getBoundingClientRect().height');
    assert(await evaluate(`[...document.querySelectorAll("#profiles-link, .hero .copy, .hero [data-icon]")]
        .every(control => control.querySelectorAll("svg.icon").length === 1 &&
            control.querySelector("svg.icon").getBBox().width > 0)`));
    await resize(375);
    await visit("profiles/", "#results article");
    await ready('!!document.querySelector(".card-heading a .icon")?.getBoundingClientRect().height');
    assert(await evaluate('document.querySelector("#filter-toggle .icon").getBBox().width > 0'));
    await resize(1280);
    await visit("profiles/" + id + "/", ".initial-reader .source-link");
    await ready('!!document.querySelector(".initial-reader .download .icon")?.getBoundingClientRect().height');
    assert(await evaluate(`[...document.querySelectorAll(".initial-reader .toolbar button, .initial-reader .toolbar a")]
        .every(control => control.querySelector("svg.icon").getBBox().width > 0)`));
    await evaluate('document.querySelector(".initial-reader .source-link").click()');
    await ready('!!document.querySelector("#guide-source").offsetHeight');
    await call("Network.setBlockedURLs", {urls: []});
    await call("Network.setCacheDisabled", {cacheDisabled: false});
}

async function inspectNavigation() {
    const path = "profiles/?q=studio";
    await visit(path, "#results .meta");
    await evaluate('document.querySelector("#results article a").click()');
    await ready('!!document.querySelector(".markdown h1")');
    await call("Runtime.evaluate", {expression: "history.back()"});
    await ready('location.search === "?q=studio" && !!document.querySelector("#results .meta")');
    assert(await evaluate('document.querySelector("#search").value === "studio"'));
    await call("Page.reload");
    await ready('!!document.querySelector("#results .meta") && document.querySelector("#search").value === "studio"');
    await visit("core/?view=files&file=scripts/manage.py", ".source.hljs");
    const content = await evaluate('document.querySelector(".source").textContent');
    const version = await evaluate('JSON.parse(document.querySelector("main").dataset.package).latest');
    const source = await fetch(base + "api/v1/files/core/" + version + "?file=scripts/manage.py");
    assert(content === (await source.json()).text, "高亮后源码与文件接口不一致");
    await evaluate('document.querySelector(".tabs nav a").click()');
    await ready('!!document.querySelector("#home:not([hidden]) #version:not(:empty)")');
    assert(await evaluate('!!document.querySelector("#release:not([hidden]) #download[href]")'));
    await visit("profiles/" + id + "/?view=files&file=profile.json", ".source.hljs");
    assert(await evaluate('document.querySelector(".file-tree [aria-current]").dataset.file === "profile.json"'));
    await visit("profiles/unknown/", "#detail h1");
    assert(await evaluate('document.querySelector("#detail h1").textContent === "未找到配置"'));
    await call("Page.navigate", {url: base + "#core"});
    await ready('location.pathname.endsWith("/core/") && !!document.querySelector(".markdown")');
}

try {
    let port;
    await until(async () => {
        const config = await readFile(join(directory, "DevToolsActivePort"), "utf8").catch(() => "");
        port = config.split("\n")[0];
        return port;
    }, "浏览器启动", 30000);
    const pages = await (await fetch("http://127.0.0.1:" + port + "/json/list")).json();
    socket = new WebSocket(pages.find(item => item.type === "page").webSocketDebuggerUrl);
    await once(socket, "open");
    socket.onmessage = ({data}) => {
        const message = JSON.parse(data);
        if (message.method === "Runtime.exceptionThrown") errors.push(message.params.exceptionDetails.text);
        const task = pending.get(message.id);
        if (!task) return;
        pending.delete(message.id);
        if (message.error) task.reject(new Error(message.error.message));
        else task.resolve(message.result);
    };
    await call("Runtime.enable");
    await call("Page.enable");
    await inspectFirstPaint();
    await resize(1280);
    await visit("", "#release:not([hidden])");
    await ready('document.getElementById("registry-link").textContent === new URL("registry.json", document.baseURI).href');
    const prompt = await evaluate('document.querySelector("#first-prompt").textContent');
    assert(prompt.includes(base + "registry.json"));
    assert.match(prompt, /允许联网.*获准后读取清单.*确认下载和安装后再下载.*独立可信渠道.*验证通过后再安装/s);
    await evaluate('document.querySelector(".hero .copy").click()');
    await ready('document.querySelector(".hero .copy").hasAttribute("data-copied") || window.getSelection().toString().includes("registry.json")');
    await visit("profiles/", "#results .meta");
    assert(await evaluate('document.querySelector("#results .meta").textContent.includes("预约作者")'));
    assert(await evaluate('!document.querySelector("#directory a[href=\'authors/\']")'));
    await visit("core/?doc=references/builder.md", '.markdown a[href*="author.md"]');
    await evaluate(`document.querySelector('.markdown a[href*="author.md"]').click()`);
    await ready('document.querySelector(".markdown h1")?.textContent === "发布与维护 Profile"');
    await resize(375);
    await evaluate('document.querySelector(".toolbar button:last-of-type").click()');
    await ready('document.querySelector(".source:not([hidden])")?.textContent.includes("scripts/author.py")');
    await resize(1280);
    await visit("profiles/" + id + "/", ".workspace .meta");
    assert(await evaluate('document.querySelector(".workspace .meta").textContent.includes("接口组")'));
    await evaluate('document.querySelector(".toolbar button:last-of-type").click()');
    await ready('!!document.querySelector(".source:not([hidden])")');
    await evaluate('document.querySelector(".toolbar button").click()');
    await ready('!!document.querySelector(".markdown:not([hidden])")');
    await inspectNavigation();
    await inspectFailures();
    await resize(375);
    await call("Emulation.setScriptExecutionDisabled", {value: true});
    await call("Page.navigate", {url: base + "core/?doc=references/author.md"});
    await ready('document.querySelector("#guide-source")?.textContent.includes("scripts/author.py")');
    assert(await evaluate('!!document.querySelector("#guide-source").offsetHeight'), "无脚本原文不可见");
    await visit("profiles/", "#results article");
    assert(await evaluate('!!document.querySelector("#results article").offsetHeight'));
    assert.deepEqual(errors, []);
    console.log("浏览器验收通过：慢网首屏、目录、作者指南、代码高亮、路由切换、错误回退、窄屏、无脚本。");
} finally {
    socket?.close();
    if (browser.exitCode === null && browser.signalCode === null) {
        const closed = once(browser, "exit");
        browser.kill();
        await closed;
    }
    await rm(directory, {recursive: true, force: true, maxRetries: 3});
}
