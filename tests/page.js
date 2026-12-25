// node page.js CHROME URL SCENARIO TMP: one scenario of tests/test_page.py, in headless Chrome
// over its DevTools pipe, so that no package is needed.
const { spawn } = require("node:child_process");
const [chrome, url, scenario, tmp] = process.argv.slice(2);

const browser = spawn(
  chrome,
  [
    "--headless=new",
    "--no-sandbox",
    "--no-first-run",
    "--remote-debugging-pipe",
    `--user-data-dir=${tmp}/chrome`,
  ],
  { stdio: ["ignore", "ignore", "ignore", "pipe", "pipe"] },
);
const waiting = new Map(),
  held = [];
let id = 0,
  buffer = "",
  sessionId,
  onSave = null, // what happens to a POST /api/lines: null passes it on
  onDelete = null; // called with a request that deletes audio, before it is passed on
function send(method, params = {}) {
  const n = ++id;
  browser.stdio[3].write(`${JSON.stringify({ id: n, method, params, sessionId })}\0`);
  return new Promise((done, fail) => waiting.set(n, { done, fail }));
}
browser.stdio[4].on("data", (data) => {
  const parts = (buffer + data).split("\0");
  buffer = parts.pop();
  for (const m of parts.map((p) => JSON.parse(p))) {
    if (m.method === "Fetch.requestPaused") {
      const { requestId, request } = m.params;
      if (!request.url.endsWith("/api/lines"))
        Promise.resolve(onDelete?.()).then(() => send("Fetch.continueRequest", { requestId }));
      else if (onSave === "fail") send("Fetch.failRequest", { requestId, errorReason: "Failed" });
      else if (onSave === "hold") held.push(requestId);
      else send("Fetch.continueRequest", { requestId });
    } else if (waiting.has(m.id)) {
      const { done, fail } = waiting.get(m.id);
      waiting.delete(m.id);
      m.error ? fail(new Error(m.error.message)) : done(m.result);
    }
  }
});

async function run(expression) {
  const r = await send("Runtime.evaluate", {
    expression,
    returnByValue: true,
    awaitPromise: true,
  });
  if (r.exceptionDetails) throw new Error(`${expression}: ${r.exceptionDetails.text}`);
  return r.result.value;
}
async function until(expression) {
  for (const end = Date.now() + 15000; Date.now() < end; ) {
    if (await run(expression)) return;
    await new Promise((r) => setTimeout(r, 50));
  }
  const seen = await run("document.body.innerText");
  throw new Error(`never true: ${expression}\n${seen}`);
}
async function expect(expression) {
  if (!(await run(expression))) throw new Error(`not true: ${expression}`);
}

const BOX = (i) => `document.querySelectorAll("#list textarea")[${i}]`,
  CHECK = `document.querySelector("#list input[type=checkbox]")`,
  STATE = `document.querySelector("#saveState").dataset.state`,
  WARNS = `!window.dispatchEvent(new Event("beforeunload", { cancelable: true }))`,
  type = (i, text) =>
    run(`${BOX(i)}.value = ${JSON.stringify(text)}; ${BOX(i)}.dispatchEvent(new Event("input"))`);

// a new filter value draws the Lines again from the server's state
async function redraw(value) {
  await run(`window.old = ${BOX(0)}; document.querySelector("#filter").value = "${value}";
    document.querySelector("#filter").dispatchEvent(new Event("change"))`);
  await until(`${BOX(0)} !== window.old`);
}

const scenarios = {
  async failedSave() {
    await until(BOX(1));
    onSave = "fail";
    await type(0, "one, fixed");
    await run(`${CHECK}.click()`);
    await type(1, "two, fixed");
    await until(`${STATE} === "error"`);
    await redraw("mixed");
    await redraw("all");
    await expect(`${BOX(0)}.value === "one, fixed" && ${BOX(1)}.value === "two, fixed"`);
    await expect(`${CHECK}.checked`);
    await expect(WARNS);
    await type(0, "one, newer");
    onSave = null;
    await until(`${STATE} === "saved"`); // by itself: nothing more is typed
    await expect(`!(${WARNS})`);
  },
  async slowSave() {
    await until(BOX(1));
    onSave = "hold";
    await type(0, "sent first");
    for (const end = Date.now() + 5000; !held.length && Date.now() < end; )
      await new Promise((r) => setTimeout(r, 50));
    await type(0, "typed during the save");
    await new Promise((r) => setTimeout(r, 1000)); // past the delay before the next save
    if (held.length !== 1) throw new Error(`${held.length} saves at once`);
    await expect(WARNS);
    onSave = null;
    await send("Fetch.continueRequest", { requestId: held[0] });
    await until(`${STATE} === "saved" && !(${WARNS})`);
    await expect(`${BOX(0)}.value === "typed during the save"`);
  },
  async failedReplace() {
    await until(BOX(1));
    onSave = "fail";
    await run(`document.querySelector("#find").value = "o";
      document.querySelector("#repl").value = "0";
      document.querySelector("#replaceAll").click()`);
    await until(`${STATE} === "error"`);
    await redraw("mixed");
    await redraw("all");
    await expect(`${BOX(0)}.value === "0ne" && ${BOX(1)}.value === "tw0"`);
    onSave = null;
    await until(`${STATE} === "saved"`);
  },
  async rejected() {
    await until(`document.body?.classList.contains("ready")`);
    const { result } = await send("Runtime.evaluate", {
      expression: `document.querySelector("#file")`,
    });
    const files = ["bad.zip", "notes.txt", "good.wav"].map((name) => `${tmp}/${name}`);
    await send("DOM.setFileInputFiles", { files, objectId: result.objectId });
    await until(`document.querySelector("[data-pick]")`);
    for (const name of ["bad.zip", "notes.txt", "good"])
      await expect(`document.querySelector("#upMsg").textContent.includes("${name}")`);
  },
  async startOver() {
    await until(BOX(1));
    onSave = "fail";
    await type(0, "never saved");
    await until(`${STATE} === "error"`);
    await run(`document.querySelector("#reset").click()`);
    await expect(`document.querySelector("#dlgMsg").textContent.includes("${tmp}/work/audio")`);
    await expect(`document.querySelector("#dlgMsg").textContent.includes("project.broken-")`);
    await run(`document.querySelector("#dlgOk").click()`);
    await until(`!document.querySelector("#list textarea")`);
    await until(`!document.querySelector("#envBox").textContent.includes("project.broken-")`);
    await expect(`document.querySelector("#saveState").textContent === ""`);
    await expect(`!(${WARNS})`);
  },
  async release() {
    await until(BOX(1));
    const player = `document.querySelector("#player")`;
    const seen = [];
    onDelete = async () => seen.push(await run(`${player}.getAttribute("src")`));
    for (const button of ["[data-key^=del-]", "#reset"]) {
      await run(`${player}.src = "/audio/" + document.querySelector("[data-pick]").dataset.pick`);
      await run(`document.querySelector("${button}").click()`);
      await run(`document.querySelector("#dlgOk").click()`);
      await until(`document.querySelector("#dlg").open`);
      await expect(`document.querySelector("#dlgMsg").textContent.includes("${tmp}/work/audio")`);
      await run(`document.querySelector("#dlgOk").click()`);
      // the dialog's close event comes a task later, and would answer the next question
      await run(`new Promise((done) => setTimeout(done, 100))`);
    }
    if (seen.join() !== "," || seen.length !== 2) throw new Error(`the player held ${seen}`);
  },
  async unpacking() {
    const host = `document.querySelector("[data-split]")`;
    const text = `${host}.querySelector(".pct")?.textContent`;
    const value = `${host}.querySelector("progress")?.value`;
    await until(`${host}?.querySelector("button")?.textContent.startsWith("Download")`);
    await run(`${host}.querySelector("button").click()`);
    await until(`/^Unpacking the files, \\d+%$/.test(${text})`);
    const first = await run(value);
    await expect(
      `document.querySelector("#instLive").textContent.includes("Unpacking the files for speaker splitting")`,
    );
    await until(`${value} > ${first}`);
    await expect(`${text} === "Unpacking the files, " + ${value} + "%"`);
    const stopped = Date.now();
    await run(`${host}.querySelector("button").click()`);
    await until(`${host}.querySelector("button").textContent.startsWith("Download")`);
    if (Date.now() - stopped > 2000) throw new Error("Stop took over two seconds");
  },
  async deleteModels() {
    const row = (name) => `document.querySelector('.mrow[data-name="${name}"]')`;
    const trash = (name) => `${row(name)}?.querySelector(".trash")`;
    const message = `document.querySelector("#dlgMsg").textContent`;
    const said = `document.querySelector("#instLive").textContent`;
    const remove = async (name) => {
      await run(`${trash(name)}.click()`);
      await until(`document.querySelector("#dlg").open`);
      return run(message);
    };
    const confirm = async (name) => {
      await run(`document.querySelector("#dlgOk").click()`);
      await until(`!${trash(name)} && ${said}.includes("is deleted")`);
      await expect(`document.activeElement === ${row(name)}.querySelector(".mact button")`);
    };
    // without a card, Whisper Small is the one in use
    await until(`${trash("small")} && ${row("small")}.textContent.includes("In use")`);
    let asked = await remove("small");
    if (!asked.includes("The app then uses Whisper Medium.")) throw new Error(asked);
    await confirm("small");
    await expect(`${said}.includes("The app then uses Whisper Medium.")`);
    await expect(`${row("medium")}.textContent.includes("In use")`);
    asked = await remove("medium");
    if (!asked.includes("No speech model is left")) throw new Error(asked);
    await confirm("medium");
    const firstStart = async () => {
      await until(`document.body?.classList.contains("ready") && ${row("small")}`);
      await expect(`!document.querySelector(".mrow.on") && !document.querySelector(".mrow .trash")`);
      await expect(`[...document.querySelectorAll(".mrow .mact button")].every((b) =>
        b.textContent.includes("Download"))`);
      await expect(`document.querySelector("#go").disabled`);
      await expect(
        `document.querySelector("#goNeed").textContent === "Download a speech model first."`,
      );
    };
    await firstStart();
    await run(`window.old = true, location.reload()`);
    await until(`!window.old`);
    await firstStart();
  },
  async deleteSplitting() {
    const host = `document.querySelector("[data-split]")`;
    const offered = `${host}?.querySelector("button")?.textContent.startsWith("Download speaker splitting")`;
    const line = `document.querySelector("#splitting")`;
    await send("Emulation.setDeviceMetricsOverride", {
      width: 375,
      height: 740,
      deviceScaleFactor: 1,
      mobile: false,
    });
    await until(`${line}?.querySelector(".trash")`);
    await expect(`${line}.textContent === "Speaker splitting is installed (3 MB)."`);
    await expect(`!document.querySelector("[data-split] .trash")`);
    await expect(`document.documentElement.scrollWidth <= 375`);
    await run(`${line}.querySelector(".trash").focus()`);
    await run(`${line}.querySelector(".trash").click()`);
    await until(`document.querySelector("#dlg").open`);
    const asked = await run(`document.querySelector("#dlgMsg").textContent`);
    for (const words of [
      "This frees 3 MB.",
      "Several people: split automatically need the download again",
    ])
      if (!asked.includes(words)) throw new Error(asked);
    await run(`document.querySelector("#dlgOk").click()`);
    const gone = `${line}?.textContent === "" && (!${host} || ${offered})`;
    await until(
      `${gone} && document.querySelector("#instLive").textContent === "Speaker splitting is deleted."`,
    );
    await expect(`document.activeElement === document.querySelector("#device")`);
    await run(`window.old = true, location.reload()`);
    await until(`!window.old && document.body?.classList.contains("ready") && ${gone}`);
  },
  async reducedMotion() {
    await until(`document.body?.classList.contains("ready")`);
    await send("Emulation.setEmulatedMedia", {
      features: [{ name: "prefers-reduced-motion", value: "reduce" }],
    });
    await run(`document.body.append(document.createElement("progress"))`);
    const style = `getComputedStyle(document.querySelector("body > progress:last-child"))`;
    await expect(`${style}.animationName === "fade" && ${style}.backgroundImage !== "none"`);
  },
  async unreadFile() {
    await until(`document.querySelectorAll("[data-pick]").length === 2`);
    const ticks = `[...document.querySelectorAll("[data-pick]")].map((c) => c.checked).join()`;
    await run(`document.querySelectorAll("[data-pick]").forEach((c) => c.checked || c.click())`);
    await run(`document.querySelector("#go").click()`);
    const end = `document.querySelector("#jobEnd").textContent`;
    await until(`${end}.includes("Not everything was transcribed")`);
    for (const words of ["broken: The file is empty.", "The other recordings are done", "Could not use the graphics card (no memory)."])
      await expect(`${end}.includes(${JSON.stringify(words)})`);
    await until(`${ticks} === "false,true"`);
  },
  async folderFromSource() {
    await until(`document.body?.classList.contains("ready")`);
    await expect(`document.querySelector("#dataFolder").textContent === "transcribey_work"`);
  },
  async folderPackaged() {
    await until(`document.body?.classList.contains("ready")`);
    await until(`document.querySelector("#dataFolder").textContent === "%LOCALAPPDATA%\\\\Transcribey"`);
  },
  async notice() {
    await until(`document.body?.classList.contains("ready")`);
    await expect(`document.querySelector("#envBox").textContent.includes("project.broken-")`);
  },
};

async function main() {
  const { targetId } = await send("Target.createTarget", { url: "about:blank" });
  ({ sessionId } = await send("Target.attachToTarget", { targetId, flatten: true }));
  const patterns = ["lines", "reset", "recording/remove"].map((p) => ({ urlPattern: `*/api/${p}` }));
  await send("Fetch.enable", { patterns });
  await send("Page.navigate", { url });
  await scenarios[scenario]();
}
main()
  .catch((e) => {
    console.error(e.message);
    process.exitCode = 1;
  })
  .finally(() => browser.kill());
