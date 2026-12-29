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
    await resize(1280);
    await visit("", "#release:not([hidden])");
    const prompt = await evaluate('document.querySelector("#first-prompt").textContent');
    assert(prompt.includes(base + "registry.json"));
    assert.match(prompt, /允许联网.*获准后读取清单.*确认下载和安装后再下载.*独立可信渠道.*验证通过后再安装/s);
    await evaluate('document.querySelector(".hero .copy").click()');
    await ready('document.querySelector(".hero .copy").hasAttribute("data-copied") || window.getSelection().toString().includes("registry.json")');
    await visit("profiles/", "#results .card-heading");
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
    await resize(375);
    await call("Emulation.setScriptExecutionDisabled", {value: true});
    await call("Page.navigate", {url: base + "core/?doc=references/author.md"});
    await ready('document.querySelector("#guide-source")?.textContent.includes("scripts/author.py")');
    assert.deepEqual(errors, []);
    console.log("浏览器验收通过：目录、作者指南、制作入口、署名、预览切换、窄屏、无脚本。");
} finally {
    socket?.close();
    if (browser.exitCode === null && browser.signalCode === null) {
        const closed = once(browser, "exit");
        browser.kill();
        await closed;
    }
    await rm(directory, {recursive: true, force: true, maxRetries: 3});
}
