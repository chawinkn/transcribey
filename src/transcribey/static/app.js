(() => {
  const $ = (s) => document.querySelector(s),
    COLORS = [
      "#2563eb",
      "#c026d3",
      "#059669",
      "#d97706",
      "#dc2626",
      "#0891b2",
      "#7c3aed",
      "#65a30d",
    ];
  const PAD_B = 0.4,
    PAD_A = 0.3;
  let S = { recordings: [], speakers: [], lines: [], env: {} },
    polling = null,
    cur = null,
    watch = null,
    checking = false,
    busy = false,
    chkNote = "",
    locked = new Set();
  const svg = (size, path) =>
    `<svg width="${size}" height="${size}" viewBox="0 0 24 24" aria-hidden="true"><path d="${path}"/></svg>`;
  const STORE = "transcribey.model",
    ACTIVE = ["waiting", "downloading", "checking", "unpacking", "converting"],
    TRASH = svg(18, "M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v5M14 11v5"),
    DOWN = svg(16, "M12 4v11M7 11l5 5 5-5M5 20h14"),
    UNVERIFIED =
      "This adds a program from the sherpa-onnx project on GitHub, which the app cannot verify.";
  let installs = {},
    instTimer = null,
    instSeq = 0,
    stateSeq = 0,
    envSeq = 0,
    picked = null;
  // storage can be blocked; the choice then lasts as long as the page
  try {
    picked = localStorage.getItem(STORE);
  } catch (_) {}
  const pending = new Set();
  const picks = new Map();
  // Recording id -> its split setting when its Lines were made, while the two differ
  const modeWas = new Map();
  const nameEl = (sp, cls = "nm") =>
    el("span", { class: cls, title: sp ? sp.name : "" }, sp ? sp.name : "?");
  const spk = (id) => S.speakers.find((s) => s.id === id),
    rec = (id) => S.recordings.find((r) => r.id === id),
    linesIn = (id) => S.lines.filter((l) => l.rec === id).length,
    col = (id) =>
      COLORS[
        Math.max(
          0,
          S.speakers.findIndex((s) => s.id === id),
        ) % COLORS.length
      ];
  const fmt = (t) => {
    if (!Number.isFinite(Number(t))) return "—";
    t = Math.max(0, Math.floor(t));
    const h = Math.floor(t / 3600),
      m = Math.floor((t % 3600) / 60),
      s = t % 60;
    return `${h ? `${h}:${String(m).padStart(2, "0")}` : String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  };
  const code = (t) => el("code", {}, t),
    codes = (names) => names.flatMap((n, i) => (i ? [", ", code(n)] : [code(n)]));
  function ask(msg, { ok = "Continue", cancel = "Cancel" } = {}) {
    const dlg = $("#dlg");
    $("#dlgMsg").replaceChildren(...[msg].flat());
    $("#dlgOk").textContent = ok;
    $("#dlgNo").textContent = cancel;
    $("#dlgNo").classList.toggle("hide", !cancel);
    dlg.returnValue = "";
    return new Promise((done) => {
      dlg.addEventListener("close", () => done(dlg.returnValue === "ok"), { once: true });
      dlg.showModal();
    });
  }
  const tell = (msg) => ask(msg, { ok: "OK", cancel: "" });
  // a select face the page can cut with an ellipsis
  const face = () => el("button", {}, el("selectedcontent"));
  const tellLeft = (folder) =>
    tell([
      "Some audio copies are still in use, so they are not deleted yet. They are in ",
      code(folder),
      ". Transcribey deletes them the next time it starts, or when you next click Start over.",
    ]);
  async function save(path, body) {
    let saved = true,
      left = null;
    try {
      left = (await api(path, body)).left;
    } catch (e) {
      saved = false;
      await tell(e.message);
    }
    await refresh();
    if (left) await tellLeft(left);
    return saved;
  }
  // a picked option can still hold the focus, so look up to its select
  const focusedKey = () => document.activeElement?.closest("[data-key]")?.dataset.key,
    focusKey = (key) =>
      key &&
      document.querySelector(`[data-key="${CSS.escape(key)}"]`)?.focus({ preventScroll: true });
  async function api(path, body) {
    const r = await fetch(path, {
      method: body === undefined ? "GET" : "POST",
      headers: { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const j = await r.json().catch(() => ({ error: "Bad reply" }));
    // a job status carries its run's error and is still a good reply
    if (!r.ok || (j.error && !j.phase)) throw new Error(j.error || r.statusText);
    return j;
  }
  function el(tag, attrs = {}, ...kids) {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (k === "class") e.className = v;
      else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
      else e.setAttribute(k, v);
    }
    for (const c of kids.flat()) if (c != null) e.append(c);
    return e;
  }

  // whether a card is here that the app cannot use yet
  const isLarge = (m) => m.size > 2.5e9;
  const TOO_SMALL = "Its memory is too small for the large models (3 GB).";
  const cardWaits = (e) => ["missing", "driver"].includes(e.nvidia?.state);
  function renderEnv() {
    const e = S.env,
      b = $("#envBox");
    b.textContent = "";
    $("#gpuHint").textContent = "";
    if (S.notice) b.append(el("div", { class: "box bad" }, S.notice));
    if (!e.engine)
      b.append(
        el(
          "div",
          { class: "box bad" },
          el("b", {}, "The transcription engine is not installed. "),
          "Open a terminal, run ",
          el("code", {}, "pip install faster-whisper"),
          ", then start this program again.",
        ),
      );
    else if (cardWaits(e))
      b.append(
        el(
          "div",
          { class: "box warn" },
          e.nvidia.state === "driver"
            ? "This app uses the processor, which is much slower. See step 2 about your NVIDIA graphics card."
            : "This app uses the processor, which is much slower than your NVIDIA graphics card. See step 2 to use the card.",
        ),
      );
    else if (e.cuda > 0)
      $("#gpuHint").textContent = e.nvidia?.small_card
        ? `NVIDIA graphics card found. ${TOO_SMALL} Choose a smaller one, such as Whisper Small.`
        : "NVIDIA graphics card found. Much faster.";
    else if (e.packaged)
      b.append(
        el(
          "div",
          { class: "box warn" },
          "This app uses the processor, because it found no NVIDIA graphics card that it can use. That is much slower: try a short recording first and choose Whisper Small.",
        ),
      );
    else
      b.append(
        el(
          "div",
          { class: "box warn" },
          "No NVIDIA graphics card was found, so the processor does the work. That is much slower: try a short recording first and choose Whisper Small.",
          el(
            "details",
            {},
            el("summary", {}, "I have an NVIDIA card. Why was it not found?"),
            el(
              "p",
              { class: "small" },
              "Update your NVIDIA driver, then run: ",
              el("code", {}, 'pip install nvidia-cublas-cu12 "nvidia-cudnn-cu12==9.*"'),
              " and start this program again. It needs a card that supports CUDA 12 (most GeForce cards from the last several years do).",
            ),
          ),
        ),
      );
    if (e.packaged) $("#dataFolder").textContent = "%LOCALAPPDATA%\\Transcribey";
    renderInstalls();
  }

  // Step 2: speech models and downloads
  const models = () => S.env.models || [];
  const customModel = () => $("#custom").value.trim();
  // without: what it would be once that model is gone
  function chosen(without) {
    const have = models()
        .filter((m) => m.state === "installed" && m.name !== without)
        .map((m) => m.name),
      device = S.env.cuda > 0 && !S.env.nvidia?.small_card ? "gpu" : "cpu",
      fallback = models().find((m) => m.default === device)?.name;
    return [picked, fallback].find((name) => have.includes(name)) || have[0] || "";
  }
  const runModel = () => customModel() || chosen();
  function storeChoice(name) {
    picked = name;
    try {
      localStorage.setItem(STORE, name);
    } catch (_) {}
  }
  async function loadState() {
    const seq = ++stateSeq,
      state = await api("/api/state");
    // replies can arrive out of order: an older one must not undo a newer env
    if (seq > envSeq) {
      envSeq = seq;
      S.env = state.env;
      // the model shown as In use is always the stored one, so a download cannot take its place
      const use = chosen();
      if (use && use !== picked) storeChoice(use);
    }
    return { ...state, env: S.env };
  }
  const modelTitle = (name) => models().find((m) => m.name === name)?.title;
  const OTHER_TITLES = { diarizer: "speaker splitting", nvidia: "NVIDIA files" };
  const titleOf = (name) => modelTitle(name) || OTHER_TITLES[name] || name;
  const bytes = (n) => (n >= 4e8 ? `${(n / 1e9).toFixed(1)} GB` : `${Math.round(n / 1e6)} MB`);
  // what a thing that is not installed offers
  function stage(name) {
    const phase = installs[name]?.phase;
    if (ACTIVE.includes(phase)) return phase === "waiting" ? "waiting" : "busy";
    return phase === "error" ? "error" : "get";
  }
  function iconButton(icon, attrs, ...kids) {
    const b = el("button", { type: "button", ...attrs });
    b.innerHTML = icon;
    b.append(...kids);
    return b;
  }
  // data-part tells focusPart() which button takes the focus over
  function dlControls(name, title, kind, key) {
    const button = (text, label, action, icon = "") =>
      iconButton(
        icon,
        {
          class: "pearl",
          "data-part": "act",
          "aria-label": label,
          ...(key && { "data-key": key }),
          onclick: () => install(name, action),
        },
        text,
      );
    const stop = () => button("Stop", `Stop downloading ${title}`, "/cancel");
    if (kind === "waiting") return [el("span", { class: "small muted" }, "Waiting"), stop()];
    if (kind === "busy")
      return [
        el("progress", { max: "100", "aria-label": `Downloading ${title}` }),
        el("span", { class: "pct small muted" }),
        stop(),
      ];
    if (kind === "error") return [button("Try again", `Try again: download ${title}`, "")];
    const size = S.env[name]?.size;
    if (!size) return [button("Download", `Download ${title}`, "", DOWN)];
    const text = `Download ${title} (${bytes(size)})`;
    return [button(text, text, "", DOWN)];
  }
  function showProgress(host, name) {
    const bar = host.querySelector("progress");
    if (!bar) return;
    const { phase, got, total } = installs[name] || {},
      step = { checking: "Checking", unpacking: "Unpacking", converting: "Converting" }[phase],
      known = (!step || phase === "unpacking") && total > 0,
      pct = known ? Math.min(100, Math.floor((got / total) * 100)) : null;
    if (pct === null) bar.removeAttribute("value");
    else bar.value = pct;
    bar.setAttribute("aria-label", `${step || "Downloading"} ${titleOf(name)}`);
    host.querySelector(".pct").textContent =
      phase === "unpacking"
        ? `Unpacking the files, ${pct ?? 0}%`
        : step || (pct === null ? "Starting" : `${pct}%`);
  }
  const focusPart = (host, part) =>
    (
      host.querySelector(`[data-part="${part}"]`) ||
      host.querySelector('[data-part="act"]') ||
      host
    ).focus({ preventScroll: true });
  // rebuilds only on a real change, so the once-a-second poll leaves focus alone
  function repaint(host, sig, paint) {
    if (host.dataset.sig === sig) return;
    const at = host.contains(document.activeElement) ? document.activeElement : null;
    paint();
    host.dataset.sig = sig;
    if (at && !at.isConnected) focusPart(host, at.dataset.part);
  }
  function buildRows() {
    const list = $("#modelRows");
    if (list.children.length) return;
    for (const m of models())
      list.append(
        el(
          "li",
          {
            class: "mrow",
            tabindex: "-1",
            "data-name": m.name,
            "aria-labelledby": `mt-${m.name} ma-${m.name}`,
          },
          el(
            "div",
            { class: "mname" },
            el("b", { id: `mt-${m.name}` }, m.title),
            el(
              "div",
              { class: "small muted" },
              el("span", { class: "mq" }, `Quality: ${m.quality}. `),
              m.note,
            ),
            el("div", { class: "small mmore" }),
          ),
          el("span", { class: "mqual small" }, el("span", { class: "sr" }, "Quality: "), m.quality),
          el(
            "span",
            { class: "msize small muted" },
            el("span", { class: "sr" }, "Size: "),
            bytes(m.size),
          ),
          el("span", { class: "mdel" }),
          el("div", { class: "mact", id: `ma-${m.name}` }),
        ),
      );
  }
  function modelNote(m, kind) {
    const notes = [];
    if (kind === "error") notes.push(el("div", { class: "mbad" }, installs[m.name].error));
    if (m.terms && kind !== "have" && kind !== "on") {
      const link = {
        "data-part": "terms",
        href: m.terms.url,
        target: "_blank",
        rel: "noopener",
        "aria-label": `Read the terms for ${m.title}`,
      };
      notes.push(
        el("div", { class: "muted" }, `${m.terms.text} `, el("a", link, "Read the terms")),
      );
    }
    return notes;
  }
  // what the delete of the model in use leads to, or ""
  function afterDelete(m) {
    if (customModel() || m.name !== chosen()) return "";
    if (m.cached)
      return "Another copy stays in the Hugging Face cache on this computer, and the app keeps using it.";
    const next = modelTitle(chosen(m.name));
    return next
      ? `The app then uses ${next}.`
      : "No speech model is left, so you must download one before the next transcription.";
  }
  async function removeModel(m, row) {
    const after = afterDelete(m),
      question = `Delete ${m.title}? This frees ${bytes(m.size)}. ${after ? `${after} ` : ""}You can download it again.`;
    if (await ask(question, { ok: "Delete" })) {
      let deleted = true;
      try {
        await api("/api/install/remove", { name: m.name });
      } catch (e) {
        deleted = false;
        await tell(e.message);
      }
      await syncInstalls();
      if (deleted) $("#instLive").textContent = `${m.title} is deleted. ${after}`.trim();
    }
    // the delete button may be gone by now
    if (!row.contains(document.activeElement)) focusPart(row, "act");
  }
  function useModel(name, row) {
    storeChoice(name);
    $("#custom").value = "";
    row.focus({ preventScroll: true });
    renderInstalls();
  }
  function rowAction(m, kind, row) {
    if (kind === "on") return [el("span", { class: "inuse" }, "In use")];
    if (kind !== "have") return dlControls(m.name, m.title, kind);
    const use = {
      type: "button",
      "data-part": "act",
      "aria-label": `Use ${m.title}`,
      onclick: () => useModel(m.name, row),
    };
    return [el("button", use, "Use")];
  }
  function trashButton(m, row) {
    return iconButton(TRASH, {
      class: "trash",
      "data-part": "del",
      "aria-label": `Delete ${m.title}`,
      title: `Delete ${m.title}`,
      onclick: () => removeModel(m, row),
    });
  }
  function renderModels() {
    buildRows();
    const use = customModel() ? "" : chosen();
    for (const m of models()) {
      const row = document.querySelector(`.mrow[data-name="${CSS.escape(m.name)}"]`),
        have = m.name === use ? "on" : "have",
        kind = m.state === "installed" ? have : stage(m.name),
        del = m.removable && kind !== "waiting" && kind !== "busy",
        error = kind === "error" ? installs[m.name].error : "";
      repaint(row, JSON.stringify([kind, del, error, m.state]), () => {
        row.classList.toggle("on", kind === "on");
        row.querySelector(".mact").replaceChildren(...rowAction(m, kind, row));
        row.querySelector(".mdel").replaceChildren(...(del ? [trashButton(m, row)] : []));
        row.querySelector(".mmore").replaceChildren(...modelNote(m, kind));
      });
      showProgress(row, m.name);
    }
  }
  async function removeDiarizer() {
    const question = `Delete speaker splitting? This frees ${bytes(S.env.diarizer.disk)}. Recordings set to Several people: split automatically need the download again before the next run.`;
    if (!(await ask(question, { ok: "Delete" }))) return;
    let deleted = true;
    try {
      await api("/api/install/remove", { name: "diarizer" });
    } catch (e) {
      deleted = false;
      await tell(e.message);
    }
    await syncInstalls();
    if (!deleted) return;
    // the whole line is gone, so the control before it takes the focus
    if ([document.body, null].includes(document.activeElement)) $("#device").focus();
    $("#instLive").textContent = "Speaker splitting is deleted.";
  }
  const trashDiarizer = () =>
    iconButton(TRASH, {
      class: "trash",
      "data-part": "del",
      "aria-label": "Delete speaker splitting",
      title: "Delete speaker splitting",
      onclick: removeDiarizer,
    });
  // Step 1: the speaker splitting download under each split Recording
  function renderSplits() {
    const d = S.env.diarizer;
    for (const host of document.querySelectorAll("[data-split]")) {
      const kind =
          !d || d.state === "installed"
            ? ""
            : d.state === "unsupported"
              ? "unsupported"
              : stage("diarizer"),
        error = kind === "error" ? installs.diarizer.error : "";
      if (!kind && host.contains(document.activeElement))
        document.querySelector(`[data-key="who-${CSS.escape(host.dataset.split)}"]`)?.focus();
      host.classList.toggle("hide", !kind);
      repaint(host, JSON.stringify([kind, error]), () => {
        if (!kind) host.replaceChildren();
        else if (kind === "unsupported")
          host.replaceChildren("Splitting into speakers is not available on this computer.");
        else
          host.replaceChildren(
            ...(error ? [el("span", { class: "mbad" }, error)] : []),
            ...dlControls("diarizer", "speaker splitting", kind, `split-${host.dataset.split}`),
            ...(kind === "get" || kind === "error" ? [el("span", {}, UNVERIFIED)] : []),
          );
      });
      showProgress(host, "diarizer");
    }
  }
  async function removeNvidia() {
    const question = S.env.nvidia.old
      ? "Delete the old NVIDIA files?"
      : `Delete the NVIDIA files? This frees ${bytes(S.env.nvidia.disk)}. The app then uses the processor until you download them again.`;
    if (!(await ask(question, { ok: "Delete" }))) return;
    try {
      await api("/api/install/remove", { name: "nvidia" });
    } catch (e) {
      await tell(e.message);
    }
    await syncInstalls();
  }
  const trashNvidia = () =>
    iconButton(TRASH, {
      class: "trash",
      "data-part": "del",
      "aria-label": "Delete NVIDIA files",
      title: "Delete NVIDIA files",
      onclick: removeNvidia,
    });
  // Step 2: the files that let the app use an NVIDIA card
  function nvidiaParts(n, kind) {
    if (kind === "driver")
      return [
        "If your NVIDIA graphics card is a GeForce GTX 16 series, RTX 20 series, or newer, update its driver to version 528.33 or later, then restart Transcribey. Older cards can't be used.",
      ];
    if (kind === "installed")
      return [el("span", {}, `NVIDIA files are installed (${bytes(n.disk)}).`), trashNvidia()];
    const controls = dlControls("nvidia", "NVIDIA files", kind, "nvidia");
    if (kind === "waiting" || kind === "busy") return controls;
    const link = el(
      "a",
      { href: "https://docs.nvidia.com/cuda/eula/index.html", target: "_blank", rel: "noopener" },
      "NVIDIA's license",
    );
    return [
      ...(kind === "error" ? [el("div", { class: "nvline mbad" }, installs.nvidia.error)] : []),
      el(
        "div",
        { class: "nvline" },
        `To use your NVIDIA graphics card, download NVIDIA's files once: ${bytes(n.size)}. ${n.small_card ? `${TOO_SMALL} ` : ""}They take ${bytes(n.disk)} of disk space, and installing needs ${bytes(n.need)} free. By downloading them, you accept `,
        link,
        ".",
      ),
      ...controls,
    ];
  }
  function renderNvidia() {
    const n = S.env.nvidia,
      host = $("#nvidia"),
      state = n?.state || "",
      kind = state === "missing" ? stage("nvidia") : state,
      error = kind === "error" ? installs.nvidia.error : "",
      old = n?.old && kind !== "waiting" && kind !== "busy";
    repaint(host, JSON.stringify([kind, error, old]), () =>
      host.replaceChildren(
        ...(kind ? nvidiaParts(n, kind) : []),
        ...(old ? [el("span", {}, "Old NVIDIA files are on this computer."), trashNvidia()] : []),
      ),
    );
    showProgress(host, "nvidia");
  }
  // Step 2: the one place that deletes speaker splitting
  function renderSplitting() {
    const disk = S.env.diarizer?.disk;
    repaint($("#splitting"), String(disk ?? ""), () =>
      $("#splitting").replaceChildren(
        ...(disk
          ? [el("span", {}, `Speaker splitting is installed (${bytes(disk)}).`), trashDiarizer()]
          : []),
      ),
    );
  }
  function renderInstalls() {
    renderNvidia();
    renderSplitting();
    renderModels();
    renderSplits();
    updateModelHint();
    const none = !runModel(),
      held = none && document.activeElement === $("#go");
    $("#go").disabled = none;
    // a disabled button drops the focus to the page
    if (held) focusPart($("#modelRows"), "act");
    $("#goNeed").textContent = none ? "Download a speech model first." : "";
  }
  function updateModelHint() {
    const h = [];
    if (customModel())
      h.push(
        "Using the model under Use a different model (advanced). Empty that box to use this list.",
      );
    else {
      const m = models().find((x) => x.name === chosen()) || {};
      if (!(S.env.cuda > 0) && m.slow) h.push("This model is very slow without a graphics card. ");
      if (S.env.cuda > 0 && S.env.nvidia?.small_card && isLarge(m))
        h.push(
          "This model doesn't fit your graphics card, so the run can move to the processor, which is much slower. ",
        );
      if (m.thai) h.push("Made for Thai, so set Language to Thai.");
    }
    $("#modelHint").textContent = h.join("");
    updatePromptHint();
  }
  function updatePromptHint() {
    const m = customModel() ? null : models().find((x) => x.name === chosen()),
      max = m?.vocabulary_max;
    let text = "";
    if (max !== undefined && $("#prompt").value.trim().length > max)
      text =
        max === 0
          ? `${m.title} does not use this list, because names and terms garble its text.`
          : `${m.title} uses only the first ${max} characters of this list, because a longer list garbles the text. Put the most important terms first.`;
    // a status region reads its text again every time it is set
    if ($("#promptHint").textContent !== text) $("#promptHint").textContent = text;
  }
  // not refresh(): a download can finish while the user types in a name or a line
  async function refreshEnv() {
    const device = () => JSON.stringify([S.env.cuda, S.env.nvidia?.state]),
      before = device();
    if (!(await loadState().catch(() => null))) return;
    // the note about the processor is rebuilt only on a change, so an open part of it stays open
    if (device() === before) renderInstalls();
    else renderEnv();
  }
  async function syncInstalls() {
    await refreshEnv();
    pollInstalls();
  }
  async function install(name, action) {
    if (pending.has(name)) return;
    pending.add(name);
    try {
      await api(`/api/install${action}`, { name });
      if (!action) {
        installs[name] = { phase: "waiting", got: 0, total: 0 };
        renderInstalls();
      }
    } catch (e) {
      await tell(e.message);
    }
    pending.delete(name);
    await pollInstalls();
  }
  async function pollInstalls() {
    clearTimeout(instTimer);
    const seq = ++instSeq,
      reply = await api("/api/installs").catch(() => null);
    if (seq !== instSeq) return;
    if (reply?.items) {
      const changed = Object.entries(reply.items).filter(
        ([name, item]) => installs[name]?.phase !== item.phase,
      );
      if (changed.some(([, item]) => item.phase === "done")) await refreshEnv();
      if (seq !== instSeq) return;
      const said = [];
      for (const [name, item] of changed) {
        if (!ACTIVE.includes(installs[name]?.phase)) continue;
        const title = titleOf(name).replace(/^s/, "S");
        const verb = name === "nvidia" ? "are" : "is";
        const unpacked = name === "nvidia" ? "the NVIDIA files" : `the files for ${titleOf(name)}`;
        if (item.phase === "unpacking") said.push(`Unpacking ${unpacked}.`);
        if (item.phase === "done") said.push(`${title} ${verb} installed.`);
        const was = name === "nvidia" ? "were" : "was";
        if (item.phase === "error") said.push(`${title} ${was} not installed. ${item.error}`);
      }
      installs = reply.items;
      if (said.length) $("#instLive").textContent = said.join(" ");
      renderInstalls();
    }
    if (Object.values(installs).some((item) => ACTIVE.includes(item.phase)))
      instTimer = setTimeout(pollInstalls, 1000);
  }
  // another tab can start, stop or delete a download
  document.addEventListener("visibilitychange", () => {
    // until the first load has worked there is nothing to bring up to date
    if (document.visibilityState === "visible" && S.env.models) syncInstalls();
  });
  $("#custom").oninput = renderInstalls;
  $("#prompt").oninput = updatePromptHint;

  $("#pick").onclick = () => $("#file").click();
  $("#file").onchange = (e) => {
    upload([...e.target.files]);
    e.target.value = "";
  };
  const dragFiles = (e) => [...(e.dataTransfer?.types || [])].includes("Files");
  document.addEventListener("dragover", (e) => {
    if (!dragFiles(e)) return;
    e.preventDefault();
    $("#drop").classList.add("over");
  });
  document.addEventListener("dragleave", (e) => {
    if (!e.relatedTarget) $("#drop").classList.remove("over");
  });
  document.addEventListener("drop", (e) => {
    e.preventDefault();
    $("#drop").classList.remove("over");
    if (e.dataTransfer.files.length) upload([...e.dataTransfer.files]);
  });
  // what the files added since the page was last idle came to
  let adding = 0,
    added = [],
    failed = [];
  function sendFile(f) {
    return new Promise((res) => {
      const x = new XMLHttpRequest(),
        fail = (why) => {
          // the reason often names the file already
          failed.push(why.includes(f.name) ? why : `${f.name}: ${why}`);
          res();
        };
      x.open("POST", `/api/upload?name=${encodeURIComponent(f.name)}`);
      x.upload.onprogress = (e) => {
        $("#upMsg").classList.remove("err");
        $("#upMsg").replaceChildren(
          "Adding ",
          code(f.name),
          `… ${Math.round(e.loaded / 1048576)} of ${Math.round(e.total / 1048576)} MB`,
        );
      };
      x.onload = () => {
        let j = {};
        try {
          j = JSON.parse(x.responseText);
        } catch (_) {}
        if (j.error || !j.added) return fail(j.error || "Could not add the file");
        added.push(...j.added);
        res();
      };
      x.onerror = x.onabort = () => fail("Could not send the file");
      x.send(f);
    });
  }
  async function upload(files) {
    if (!adding++) {
      added = [];
      failed = [];
    }
    for (const f of files) await sendFile(f);
    adding--;
    $("#upMsg").classList.toggle("err", failed.length > 0);
    $("#upMsg").replaceChildren(
      ...(added.length ? [el("div", {}, "Added ", ...codes(added))] : []),
      ...failed.map((why) => el("div", {}, `Not added. ${why}`)),
    );
    await refresh();
    for (const r of S.recordings) picks.set(r.id, true);
    renderPeople();
  }
  function runText(r) {
    const name = (c) => ({ th: "Thai", en: "English" })[c] || c,
      lang = r.language === "auto" ? `auto (${name(r.detected) || "?"})` : name(r.language);
    return [
      modelTitle(r.model) || r.model.split(/[\\/]/).pop(),
      lang,
      new Date(r.at * 1000).toLocaleDateString(undefined, { day: "numeric", month: "short" }),
    ].join(" · ");
  }
  function whoSelect(r) {
    const state = S.env.diarizer?.state,
      opt = (value, text) => el("option", { value }, text),
      split = opt(
        "split",
        `Several people: split automatically${state === "unsupported" ? " (not available on this computer)" : ""}`,
      );
    split.disabled = state === "unsupported";
    const elsewhere =
        S.recordings.some((o) => o.id !== r.id && o.speaker === r.speaker) ||
        S.lines.some((l) => l.rec !== r.id && l.spk === r.speaker),
      fresh = r.split ? linesIn(r.id) > 0 : elsewhere;
    const sel = el(
      "select",
      { "aria-label": `Who speaks in ${r.name}`, "data-key": `who-${r.id}`, "data-lock": r.id },
      face(),
      el(
        "optgroup",
        { label: "One person, the whole file" },
        r.split ? opt("one", "One person") : null,
        S.speakers.map((sp) => opt(sp.id, sp.name)),
        fresh ? opt("new", "A new person") : null,
      ),
      split,
    );
    sel.value = r.split ? "split" : r.speaker;
    sel.onchange = async () => {
      const v = sel.value,
        to = v === "split",
        named = !to && v !== "one",
        mine = S.lines.filter((l) => l.rec === r.id);
      if (named && new Set(mine.map((l) => l.spk)).size > 1) {
        const who = v === "new" ? "a new person" : spk(v).name;
        const ok = await ask(
          `Put all ${mine.length} lines of ${r.name} under ${who}? The split into speakers is lost. This can't be undone.`,
          { ok: "Move all lines" },
        );
        if (!ok) {
          sel.value = r.split ? "split" : r.speaker;
          sel.focus();
          return;
        }
      }
      const body = { id: r.id, split: to };
      if (named) body.speaker = v;
      if (await save("/api/recording", body)) {
        // naming a person moves the Lines at once, so nothing waits for the next run
        if (named) modeWas.delete(r.id);
        else if (to !== r.split && mine.length) {
          if (modeWas.get(r.id) === to) modeWas.delete(r.id);
          else modeWas.set(r.id, r.split);
        }
      }
      const key = document.activeElement === document.body ? `who-${r.id}` : focusedKey();
      renderPeople();
      focusKey(key);
    };
    return el("label", { class: "small who-speaks" }, "Who speaks", sel);
  }
  function lockRows() {
    for (const c of document.querySelectorAll("[data-lock]")) {
      c.disabled = locked.has(c.dataset.lock);
      c.title = c.disabled ? "Stop the transcription first" : "";
    }
  }
  function renderConv() {
    $("#conv").classList.toggle("hide", S.recordings.length < 2);
    $(S.separate ? "#convSep" : "#convOne").checked = true;
  }
  for (const input of document.querySelectorAll('[name="conv"]'))
    input.onchange = async () => {
      try {
        await api("/api/separate", { separate: input.value === "separate" });
      } catch (e) {
        renderConv();
        await tell(e.message);
        $('[name="conv"]:checked').focus();
        return;
      }
      await refresh();
    };
  function renderPeople() {
    renderConv();
    const box = $("#people");
    box.textContent = "";
    if (!S.recordings.length) {
      box.append(el("p", { class: "muted small" }, "No recordings yet."));
      return;
    }
    box.append(el("h3", {}, "Recordings"));
    for (const r of S.recordings) {
      const n = linesIn(r.id),
        nm = el("input", {
          type: "text",
          value: r.name,
          title: r.name,
          "aria-label": `Recording name for ${r.name}`,
          "data-key": `rec-${r.id}`,
        });
      const pk = el("input", {
        type: "checkbox",
        "aria-label": `Transcribe ${r.name}`,
        "data-key": `pick-${r.id}`,
      });
      pk.checked = picks.has(r.id) ? picks.get(r.id) : n === 0;
      pk.dataset.pick = r.id;
      pk.onchange = () => picks.set(r.id, pk.checked);
      nm.onchange = () => save("/api/recording", { id: r.id, name: nm.value });
      box.append(
        el(
          "div",
          { class: "person" },
          el("span", {
            class: "dot",
            style: `background:${r.split ? "var(--faint)" : col(r.speaker)}`,
          }),
          nm,
          el("span", { class: "small muted" }, r.duration ? fmt(r.duration) : "length unknown"),
          el("span", { class: `pill${n ? " ok" : ""}` }, n ? `${n} lines` : "no transcript yet"),
          n && r.run
            ? el(
                "span",
                { class: "small muted", title: "Settings of the run that produced these lines" },
                runText(r.run),
              )
            : null,
          whoSelect(r),
          el("label", { class: "small" }, pk, " transcribe"),
          el(
            "button",
            {
              class: "danger",
              "aria-label": `Remove ${r.name}`,
              "data-key": `del-${r.id}`,
              "data-lock": r.id,
              onclick: async () => {
                if (!(await ask(["Remove ", code(r.name), " and its lines?"], { ok: "Remove" })))
                  return;
                const i = S.recordings.findIndex((o) => o.id === r.id),
                  near = S.recordings[i + 1] || S.recordings[i - 1];
                releaseAudio();
                if (!(await save("/api/recording/remove", { id: r.id }))) focusKey(`del-${r.id}`);
                else if (near) focusKey(`rec-${near.id}`);
                else $("#pick").focus();
              },
            },
            "Remove",
          ),
          r.split ? el("div", { class: "small muted rowhint split", "data-split": r.id }) : null,
          modeWas.has(r.id)
            ? el(
                "p",
                { class: "small muted rowhint" },
                "Tick transcribe and run step 2 again to apply this.",
              )
            : null,
        ),
      );
    }
    lockRows();
    renderSplits();
  }

  // Step 3: Speakers
  async function merge(from, into) {
    const n = S.lines.filter((l) => l.spk === from.id).length;
    const ok = await ask(
      `Merge ${from.name} into ${into.name}? ${n} line${n === 1 ? " moves" : "s move"}. This can't be undone.`,
      { ok: "Merge" },
    );
    if (ok) {
      await save("/api/speaker/merge", { from: from.id, into: into.id });
      document.querySelector(`[data-key="spk-${CSS.escape(into.id)}"]`)?.focus();
    }
    return ok;
  }
  function playSample(id) {
    const off = (l) => Math.abs(l.end - l.start - 5),
      best = S.lines.filter((l) => l.spk === id).sort((a, b) => off(a) - off(b))[0];
    if (best) playRange({ ...best, sample: true });
  }
  function speakerRow(sp) {
    const mine = S.lines.filter((l) => l.spk === sp.id),
      ids = new Set(mine.map((l) => l.rec)),
      others = S.speakers.filter((o) => o.id !== sp.id),
      heard = others.filter((o) => S.lines.some((l) => l.spk === o.id));
    for (const r of S.recordings) if (r.speaker === sp.id) ids.add(r.id);
    const names = [...ids].map((id) => rec(id)?.name).join(", "),
      nm = el("input", {
        type: "text",
        value: sp.name,
        title: sp.name,
        "aria-label": `Name of ${sp.name}`,
        "data-key": `spk-${sp.id}`,
      });
    nm.onchange = async () => {
      const name = nm.value.trim(),
        twin = others.find((o) => o.name === name);
      if (name && !twin) return save("/api/speaker", { id: sp.id, name });
      if (twin && (await merge(sp, twin))) return;
      nm.value = sp.name;
      if (twin) nm.focus();
    };
    const play = el(
      "button",
      {
        class: "play",
        "aria-label": `Play a sample of ${sp.name}`,
        "data-key": `play-${sp.id}`,
        onclick: () => playSample(sp.id),
      },
      "▶",
    );
    let same = null;
    if (heard.length) {
      same = el(
        "select",
        { "aria-label": `Same person as, for ${sp.name}`, "data-key": `same-${sp.id}` },
        face(),
        el("option", { value: "" }, "Same person as…"),
        heard.map((o) => el("option", { value: o.id }, o.name)),
      );
      same.onchange = async () => {
        const into = spk(same.value);
        if (into && !(await merge(sp, into))) {
          same.value = "";
          same.focus();
        }
      };
    }
    return el(
      "div",
      { class: "person speaker" },
      el("span", { class: "dot", style: `background:${col(sp.id)}` }),
      nm,
      el("span", { class: "pill" }, `${mine.length} line${mine.length === 1 ? "" : "s"}`),
      el("span", { class: "small muted nm recs", title: names }, names),
      play,
      same,
    );
  }
  function renderSpeakers() {
    const box = $("#speakers");
    box.textContent = "";
    if (!S.lines.length) return;
    box.append(
      el("h3", {}, "Speakers"),
      el(
        "p",
        { class: "small muted" },
        "Play a sample, then name each speaker. If two are the same person, merge them.",
      ),
      ...S.speakers.filter((sp) => S.lines.some((l) => l.spk === sp.id)).map(speakerRow),
    );
  }

  const runOpts = () => ({
    model: runModel(),
    language: $("#lang").value,
    device: $("#device").value,
    prompt: $("#prompt").value,
  });
  const unchecked = () => S.recordings.filter((r) => !r.speech && linesIn(r.id));
  function renderCheck() {
    const todo = unchecked();
    $("#chkBox").classList.toggle("hide", !todo.length && !checking && !chkNote);
    if (!checking) {
      $("#chk").textContent = "Check for missed speech";
      $("#chk").disabled = false;
      if (chkNote || !todo.length) $("#chkMsg").textContent = chkNote;
      else
        $("#chkMsg").replaceChildren(
          "Not checked yet for ",
          ...codes(todo.map((s) => s.name)),
          ". Takes seconds and changes no line.",
        );
    }
  }
  $("#chk").onclick = async () => {
    if (checking) {
      api("/api/cancel", {});
      $("#chk").disabled = true;
      return;
    }
    chkNote = "";
    $("#jobEnd").textContent = "";
    try {
      await api("/api/transcribe", {
        ...runOpts(),
        recordings: unchecked().map((r) => r.id),
        check: true,
      });
      poll();
    } catch (e) {
      chkNote = e.message;
      renderCheck();
    }
  };
  $("#go").onclick = async () => {
    const ids = [...document.querySelectorAll("[data-pick]")]
      .filter((c) => c.checked)
      .map((c) => c.dataset.pick);
    if (!ids.length) {
      $("#goHint").textContent = S.recordings.length
        ? "Tick at least one recording first."
        : "Add a recording first (step 1).";
      return;
    }
    // as shown at the click: refresh() can find the model gone, and the server then names it
    const opts = runOpts();
    await refresh();
    const redo = S.recordings.filter((r) => ids.includes(r.id) && r.touched).map((r) => r.name);
    if (
      redo.length &&
      !(await ask(
        [
          "Transcribing ",
          ...codes(redo),
          " again replaces their lines, including your fixes and reviewed ticks. Continue?",
        ],
        { ok: "Transcribe again" },
      ))
    )
      return;
    $("#goHint").textContent = "";
    $("#jobEnd").textContent = "";
    try {
      await api("/api/transcribe", { ...opts, recordings: ids });
      poll();
    } catch (e) {
      $("#jobEnd").append(el("div", { class: "box bad" }, e.message));
    }
  };
  async function again(recId, start, end) {
    if (busy) return;
    const opts = runOpts();
    await refresh();
    const r = rec(recId),
      mid = (l) => (l.start + l.end) / 2,
      edited = S.lines.filter(
        (l) => l.rec === recId && l.edited && mid(l) >= start && mid(l) <= end,
      ).length;
    if (
      edited &&
      !(await ask(
        [
          `${fmt(start)} – ${fmt(end)} of `,
          code(r.name),
          ` holds ${edited} line${edited > 1 ? "s" : ""} you edited. Transcribing this part again replaces ${edited > 1 ? "them" : "it"}. Continue?`,
        ],
        { ok: "Transcribe again" },
      ))
    )
      return;
    $("#jobEnd").textContent = "";
    try {
      await api("/api/transcribe", { ...opts, recordings: [recId], start, end });
      poll();
    } catch (e) {
      // the button is in step 3, far from the message box in step 2
      await tell(e.message);
    }
  }
  function againBtn(recId, start, end) {
    const b = el(
      "button",
      { class: "again", onclick: () => again(recId, start, end) },
      "transcribe this part again",
    );
    b.disabled = busy;
    return b;
  }
  $("#stop").onclick = () => {
    api("/api/cancel", {});
    $("#stop").disabled = true;
    $("#stop").textContent = "Stopping…";
  };
  function drawLane(cv, spans, dur, color, head) {
    const dpr = window.devicePixelRatio || 1,
      w = cv.clientWidth,
      h = cv.clientHeight;
    cv.width = w * dpr;
    cv.height = h * dpr;
    if (!dur) return;
    const g = cv.getContext("2d");
    g.scale(dpr, dpr);
    g.fillStyle = color;
    for (const [a, b] of spans) g.fillRect((a / dur) * w, 0, Math.max(1.5, ((b - a) / dur) * w), h);
    if (head && spans.length) {
      g.fillStyle = getComputedStyle(document.body).color;
      g.fillRect(Math.min(w - 3, (spans[spans.length - 1][1] / dur) * w), 0, 3, h);
    }
  }
  function renderLanes(j) {
    const box = $("#lanes");
    box.textContent = "";
    if (j.check) return;
    (j.ids || []).forEach((id, i) => {
      const r = rec(id),
        spans = j.spans?.[id] || [],
        now = i === j.index,
        cv = el("canvas", { class: "lane", "aria-hidden": "true" });
      box.append(
        el(
          "div",
          { class: `lanerow ${now ? "now" : i < j.index ? "done" : "wait"}` },
          nameEl(r, "small nm"),
          cv,
          el(
            "span",
            { class: "small muted" },
            i > j.index ? "waiting" : `${spans.length} lines${now ? " so far" : ""}`,
          ),
        ),
      );
      const color = r?.speaker
        ? col(r.speaker)
        : getComputedStyle(document.body).getPropertyValue("--accent");
      drawLane(cv, spans, r?.duration || spans.at(-1)?.[1] || 0, color, now);
    });
  }
  function renderSteps() {
    const count = S.recordings.length,
      lines = S.lines.length,
      transcribed = count > 0 && S.recordings.every((r) => linesIn(r.id)),
      reviewed = lines > 0 && S.lines.every((l) => l.ok),
      step = {
        s1: count ? "done" : "current",
        s2: !count ? "todo" : transcribed && !busy ? "done" : "current",
        s3: !lines ? "todo" : busy ? "open" : reviewed ? "done" : "current",
        s4: lines ? "current" : "todo",
      };
    for (const [id, v] of Object.entries(step)) $(`#${id}`).dataset.step = v;
  }
  function poll() {
    clearInterval(polling);
    tick();
    polling = setInterval(tick, 1000);
  }
  async function tick() {
    const j = await api("/api/status").catch(() => null);
    if (!j?.phase) return;
    const running = !!j.running;
    checking = running && !!j.check;
    busy = running;
    locked = new Set(running ? j.ids : []);
    lockRows();
    for (const b of document.querySelectorAll(".again")) b.disabled = running;
    renderSteps();
    renderCheck();
    if (running && !j.check) $("#chk").disabled = true;
    $("#job").classList.toggle("hide", false);
    $("#go").classList.toggle("hide", running);
    $("#stop").classList.toggle("hide", !running);
    $("#stop").disabled = !running;
    if (running && $("#stop").textContent === "Stopping…" && !j.cancel)
      $("#stop").textContent = "Stop";
    if (running) showRun(j);
    else await showEnd(j);
  }
  function showRun(j) {
    if (j.phase === "loading") $("#jobWho").textContent = "Getting the model ready…";
    else $("#jobWho").replaceChildren(`Recording ${j.index + 1} of ${j.count}: `, code(j.who));
    const frac = j.check
      ? j.index / j.count
      : j.dur > 0
        ? Math.min(1, (j.index + j.pos / j.dur) / j.count)
        : 0;
    $("#jobBar").style.width = `${j.phase === "loading" ? 3 : frac * 100}%`;
    let t = j.message || "";
    if (j.check) {
      $("#chk").textContent = "Stop";
      $("#chkMsg").textContent = `Recording ${j.index + 1} of ${j.count}: ${j.message}`;
    } else if (j.phase === "working" && j.message) {
      t += ` · ${fmt(j.elapsed)} elapsed`;
    } else if (j.phase === "working") {
      const listen = j.listen ?? j.elapsed;
      t =
        `Heard ${fmt(j.pos)}` +
        (j.dur ? ` of ${fmt(j.dur)}` : "") +
        ` · ${fmt(j.elapsed)} elapsed · using the ${j.device === "cuda" ? "graphics card" : "processor"}`;
      if (j.pos > 20 && j.dur && listen > 10) {
        const left = (j.dur - j.pos) * (listen / Math.max(1, (j.audio_done || 0) + j.pos));
        t += ` · about ${fmt(left)} left for this recording`;
      }
    }
    $("#jobText").textContent = t;
    $("#jobNote").textContent = j.note || "";
    renderLanes(j);
    $("#live").textContent = "";
    for (const r of j.recent || []) $("#live").append(el("div", {}, r));
  }
  function unreadList(unread) {
    if (!unread.length) return null;
    return el(
      "div",
      {},
      "Could not read these recordings, so nothing changed there:",
      el("ul", {}, ...unread.map(([, name, why]) => el("li", {}, code(name), `: ${why}`))),
    );
  }
  function endBox(j, skipped, unread) {
    if (j.phase === "error") {
      const split = j.failed === "split";
      return [
        "bad",
        el(
          "b",
          {},
          split ? "Finding who speaks stopped with an error. " : "Whisper stopped with an error. ",
        ),
        j.error,
        unreadList(unread),
        el(
          "p",
          { class: "small" },
          split
            ? "Nothing you did is lost. To transcribe it anyway, choose one person under Who speaks, then start again."
            : 'Nothing you did is lost. Try a smaller speech model, or choose "Processor only", then start again.',
        ),
        el(
          "details",
          {},
          el("summary", {}, "Technical details"),
          el(
            "pre",
            {},
            `${j.error}\n${j.trace || ""}\nengine python ${S.env.py} cuda=${S.env.cuda}`,
          ),
        ),
      ];
    }
    if (j.phase === "cancelled")
      return [
        "warn",
        "Stopped. Recordings that finished were saved; the one in progress kept its previous lines.",
        unreadList(unread),
      ];
    const failed = skipped.length + unread.length;
    if (failed) {
      const one = skipped.length === 1;
      return [
        "warn",
        el("b", {}, j.check ? "Not fully checked. " : "Not everything was transcribed. "),
        skipped.length
          ? el(
              "div",
              {},
              "No speakers were found in ",
              codes(skipped.map((id) => rec(id)?.name || "?")),
              `, so nothing changed there. To transcribe ${one ? "it" : "them"} anyway, choose one person ${one ? "" : "for each "}under Who speaks, then start again.`,
            )
          : null,
        unreadList(unread),
        j.ids.length > failed ? "The other recordings are done." : null,
      ];
    }
    if (j.phase !== "done") return null;
    const note = j.check && j.note;
    return [
      note ? "warn" : "ok",
      el("b", {}, note ? "Not fully checked. " : "Done. "),
      note ||
        (j.check
          ? `Checked in ${fmt(j.seconds)}. Missed speech rows now show in Transcript lines in step 3.`
          : j.stretch
            ? `That part was transcribed again in ${fmt(j.seconds)}. Open Transcript lines in step 3.`
            : `Finished in ${fmt(j.seconds)}. Open Transcript lines in step 3. Start with "unsure", then "TH/EN", where the model slips most.`),
    ];
  }
  async function showEnd(j) {
    clearInterval(polling);
    polling = null;
    chkNote = j.check ? j.error || j.note || "" : "";
    $("#review").open = false;
    $("#job").classList.add("hide");
    const skipped = (j.phase === "done" && j.skipped) || [],
      unread = j.unread || [],
      left = [...skipped, ...unread.map(([id]) => id)]; // nothing changed in these
    $("#jobEnd").textContent = "";
    const box = endBox(j, skipped, unread);
    if (box) {
      const [kind, ...content] = box;
      $("#jobEnd").append(el("div", { class: `box ${kind}` }, ...content));
    }
    // a run's warnings, such as why it used the processor; a check shows them as its result
    if (j.note && !j.check) $("#jobEnd").append(el("div", { class: "box warn" }, j.note));
    if (j.phase === "done" && !(left.length && left.length === j.ids.length))
      $("#newTag").hidden = false;
    // a failed or skipped Recording stays ticked, ready to start again
    const full = !j.check && !j.stretch;
    if (j.phase !== "error") picks.clear();
    if (full) for (const id of j.phase === "error" ? j.ids || [] : left) picks.set(id, true);
    if (j.phase === "done" && full)
      for (const id of j.ids || []) if (!left.includes(id)) modeWas.delete(id);
    await refresh();
  }

  // edits the server has not confirmed: Line id -> {id, ...changed fields}
  const pend = new Map();
  let saveT = null,
    saving = null,
    saves = 0; // confirmed ones
  function saveState(state, text) {
    $("#saveState").textContent = text;
    $("#saveState").dataset.state = state;
  }
  function saveSoon(delay) {
    clearTimeout(saveT);
    saveT = setTimeout(autosave, delay);
  }
  function queue(id, patch) {
    // a new object each time, so that a save can tell that the edit changed while it was sent
    pend.set(id, { ...pend.get(id), id, ...patch });
    saveState("saving", "Saving…");
    saveSoon(600);
  }
  async function sendEdits() {
    const u = [...pend.values()];
    try {
      await api("/api/lines", { updates: u });
    } catch (e) {
      saveState("error", `Not saved: ${e.message}. Trying again…`);
      saveSoon(3000);
      return false;
    }
    saves++;
    for (const x of u) if (pend.get(x.id) === x) pend.delete(x.id);
    if (!pend.size) saveState("saved", "Saved");
    return true;
  }
  // one request at a time, so that an older edit never arrives after a newer one
  async function flush() {
    while (saving) await saving;
    if (!pend.size) return true;
    saving = sendEdits();
    const ok = await saving;
    saving = null;
    return ok;
  }
  async function autosave() {
    // a moved Line changes the Speakers, so the page must be drawn again
    const moved = [...pend.values()].some((u) => u.spk);
    if ((await flush()) && moved) await refresh();
  }
  // the server's Lines do not hold what is still unsaved
  function applyPending() {
    for (const u of pend.values()) {
      const l = S.lines.find((x) => x.id === u.id);
      if (!l) continue;
      const r = rec(l.rec);
      if (r) r.touched = true; // so that a new run asks before it replaces the edit
      if (u.ok !== undefined) l.ok = u.ok;
      if (u.spk && u.spk !== "new") l.spk = u.spk;
      if (u.text !== undefined) {
        Object.assign(l, { text: u.text, edited: true, unsure: false });
        l.reasons = [];
        l.unsure_words = [];
      }
    }
  }
  // a line leaves the filter once it is reviewed; keep holds its place
  function visible(keep) {
    const f = $("#filter").value;
    return S.lines.filter(
      (l) =>
        l.id === keep ||
        f === "all" ||
        (f === "todo" && !l.ok) ||
        (f === "check" && !l.ok && l.unsure) ||
        (f === "mixed" && l.mixed),
    );
  }
  const rows = () =>
    S.recordings.flatMap((r) =>
      (r.missed || []).map((m) => ({
        row: true,
        id: `m${r.id}-${m.start}`,
        rec: r.id,
        start: m.start,
        end: m.end,
      })),
    );
  const apart = () => S.separate && S.recordings.length > 1;
  function byPlace(a, b) {
    const at = (x) => S.recordings.findIndex((r) => r.id === x.rec);
    return (apart() ? at(a) - at(b) : 0) || a.start - b.start;
  }
  function shown(keep) {
    const ls = visible(keep);
    return $("#filter").value === "mixed" ? ls : [...ls, ...rows()].sort(byPlace);
  }
  function recHead(id) {
    const n = linesIn(id);
    return el(
      "h3",
      { class: "rechead" },
      el("span", {}, rec(id)?.name || "?"),
      el("span", { class: "small muted" }, `${n} line${n === 1 ? "" : "s"}`),
    );
  }
  function renderSave() {
    const zip = S.separate && new Set(S.lines.map((l) => l.rec)).size > 1;
    for (const a of document.querySelectorAll("#s4 a.btn"))
      a.textContent = a.textContent.replace(
        /\(\.\w+\)/,
        `(.${zip ? "zip" : a.pathname.split(".").pop()})`,
      );
    $("#mergeNote").textContent = zip
      ? "and each recording is its own file inside the .zip."
      : "with everyone merged in time order.";
  }
  function nextCheck(id) {
    const v = shown(id),
      nx = v.slice(v.findIndex((x) => x.id === id) + 1).find((x) => x.row || (x.unsure && !x.ok));
    if (!nx) return;
    const e = document.querySelector(`[data-id="${nx.id}"]`);
    e?.querySelector(nx.row ? ".play" : "textarea")?.focus();
    e?.scrollIntoView({ block: "center", behavior: "smooth" });
    playRange(nx);
  }
  function gone(r) {
    const s = rec(r.rec);
    s.missed = s.missed.filter((m) => m.start !== r.start || m.end !== r.end);
  }
  const rowColor = (r) => {
    const who = rec(r.rec)?.speaker;
    return who ? col(who) : "var(--faint)";
  };
  function missedRow(r) {
    const play = el("button", { class: "play", onclick: () => playRange(r) }, "▶");
    play.addEventListener("keydown", (e) => {
      if (e.altKey && e.key === "ArrowDown") {
        e.preventDefault();
        nextCheck(r.id);
      }
    });
    return el(
      "div",
      { class: "line missed", "data-id": r.id },
      el(
        "div",
        { class: "meta" },
        el("div", {}, play),
        el(
          "div",
          { class: "who" },
          el("span", { class: "dot", style: `background:${rowColor(r)}` }),
          nameEl(rec(r.rec)),
        ),
        el("div", { class: "t" }, `${fmt(r.start)} – ${fmt(r.end)}`),
      ),
      el(
        "div",
        {},
        el("b", {}, "Missed speech"),
        ` · ${(r.end - r.start).toFixed(1)} s of voice with no line`,
        el(
          "div",
          { class: "acts" },
          el(
            "button",
            {
              onclick: async () => {
                const l = await api("/api/line/add", { rec: r.rec, start: r.start, end: r.end });
                await refresh();
                document.querySelector(`[data-id="${l.line.id}"] textarea`)?.focus();
              },
            },
            "+ add line here",
          ),
          againBtn(r.rec, r.start, r.end),
          el(
            "button",
            {
              onclick: async () => {
                await api("/api/missed/dismiss", { rec: r.rec, start: r.start, end: r.end });
                gone(r);
                renderLines();
              },
            },
            "dismiss",
          ),
        ),
      ),
    );
  }
  function lineSpeaker(l) {
    const who = el(
      "select",
      {
        class: "whosel",
        "aria-label": `Speaker of the line at ${fmt(l.start)}`,
        title: spk(l.spk)?.name || "",
        "data-key": `line-${l.id}`,
      },
      face(),
      S.speakers.map((s) => el("option", { value: s.id }, s.name)),
      el("option", { value: "new" }, "New speaker"),
    );
    who.value = l.spk;
    who.onchange = async () => {
      await flush();
      queue(l.id, { spk: who.value });
      await autosave();
    };
    return who;
  }
  function lineTags(l) {
    const tags = el("div", { class: "tags" });
    if (l.mixed) tags.append(el("span", { class: "tag" }, "TH/EN"));
    if (l.unsure) {
      const w = l.unsure_words.map(([a, b]) => l.text.slice(a, b)),
        n = w.length > 3 ? ` +${w.length - 3}` : "";
      const why = el(
        "span",
        { class: "why" },
        l.reasons
          .map((r) => (r === "unsure word" ? `unsure word: ${w.slice(0, 3).join(", ")}${n}` : r))
          .join(" · "),
      );
      tags.append(el("span", { class: "tag low" }, "unsure"), why);
    }
    return tags;
  }
  function lineRow(l) {
    const who = lineSpeaker(l),
      ta = el("textarea", { lang: "th", spellcheck: "false" });
    ta.value = l.text;
    let mir = null,
      at = 0;
    if (l.unsure_words?.length) {
      mir = el("div", { class: "mirror", "aria-hidden": "true" });
      for (const [a, b] of l.unsure_words) {
        mir.append(l.text.slice(at, a), el("u", {}, l.text.slice(a, b)));
        at = b;
      }
      mir.append(l.text.slice(at));
    }
    const ck = el("input", { type: "checkbox" });
    ck.checked = l.ok;
    const row = el("div", {
      class: `line${l.ok ? " done" : ""}`,
      "data-id": l.id,
      style: `--spk:${col(l.spk)}`,
    });
    const tags = lineTags(l);
    row.append(
      el(
        "div",
        { class: "meta" },
        el("div", {}, el("button", { class: "play", onclick: () => playLine(l.id) }, "▶")),
        el(
          "div",
          { class: "who" },
          el("span", { class: "dot", style: `background:${col(l.spk)}` }),
          who,
        ),
        el("div", { class: "t" }, `${fmt(l.start)} – ${fmt(l.end)}`),
        tags,
      ),
      el(
        "div",
        {},
        el("div", { class: "hl" }, ta, mir),
        el(
          "div",
          { class: "acts" },
          el("label", {}, ck, " reviewed"),
          el(
            "button",
            {
              onclick: async () => {
                await flush();
                const r = await api("/api/line/add", { after: l.id });
                S.lines.push(r.line);
                S.lines.sort(byPlace);
                renderLines();
                document.querySelector(`[data-id="${r.line.id}"] textarea`)?.focus();
              },
            },
            "+ line below",
          ),
          el(
            "button",
            {
              class: "danger",
              onclick: async () => {
                if (!l.text || (await ask("Delete this line?", { ok: "Delete" }))) {
                  const ids = [...$("#list").querySelectorAll("textarea")].map(
                      (t) => t.closest(".line").dataset.id,
                    ),
                    i = ids.indexOf(l.id),
                    near = ids[i + 1] || ids[i - 1];
                  await api("/api/line/delete", { id: l.id });
                  await refresh();
                  document.querySelector(`[data-id="${near}"] textarea`)?.focus();
                }
              },
            },
            "delete",
          ),
          (l.reasons || []).includes("missed speech") ? againBtn(l.rec, l.start, l.end) : null,
          l.edited ? el("span", { class: "tag" }, "edited") : null,
        ),
      ),
    );
    ta.addEventListener("input", () => {
      mir?.remove();
      tags.querySelector(".why")?.remove();
      tags.querySelector(".low")?.remove();
      l.unsure_words = [];
      l.reasons = [];
      l.unsure = false;
      l.text = ta.value;
      autosize(ta);
      queue(l.id, { text: ta.value });
    });
    const setReviewed = (ok) => {
      l.ok = ck.checked = ok;
      row.classList.toggle("done", ok);
      queue(l.id, { ok });
      counts();
    };
    ck.onchange = () => setReviewed(ck.checked);
    ta.addEventListener("keydown", (e) => {
      if (e.altKey && e.key === "Enter") {
        e.preventDefault();
        setReviewed(true);
        const v = visible(l.id),
          i = v.findIndex((x) => x.id === l.id),
          nx = v[i + 1];
        if (nx) {
          document.querySelector(`[data-id="${nx.id}"] textarea`)?.focus();
          playLine(nx.id);
        }
      } else if (e.altKey && e.key === "ArrowDown") {
        e.preventDefault();
        nextCheck(l.id);
      }
    });
    return row;
  }
  function counts() {
    const n = S.lines.length,
      d = S.lines.filter((l) => l.ok).length;
    const c = S.lines.filter((l) => !l.ok && l.unsure).length + rows().length;
    const box = $("#counts"),
      sum = $("#sumCheck");
    box.textContent = "";
    if (n) {
      const bar = el("i");
      bar.style.width = `${(d / n) * 100}%`;
      box.append(el("span", { class: "meter" }, bar), el("b", {}, String(d)), ` of ${n} reviewed`);
      if (c) box.append(el("span", { class: "unsure-n" }, `${c} unsure`));
    }
    sum.textContent = c ? `${c} unsure` : n && d === n ? "All reviewed" : "";
    sum.dataset.k = c ? "check" : "done";
  }
  function autosize(t) {
    t.style.height = "auto";
    t.style.height = `${Math.max(40, t.scrollHeight + 2)}px`;
  }
  function renderLines() {
    const list = $("#list");
    list.textContent = "";
    for (const id of ["#s3", "#s4"]) $(id).classList.toggle("hide", !S.lines.length);
    counts();
    renderSpeakers();
    renderSave();
    let under = null;
    for (const l of shown()) {
      if (apart() && l.rec !== under) {
        under = l.rec;
        list.append(recHead(under));
      }
      list.append(l.row ? missedRow(l) : lineRow(l));
    }
    const tas = [...list.querySelectorAll("textarea")]; // batch: one layout, not one per line
    for (const t of tas) t.style.height = "auto";
    const hs = tas.map((t) => t.scrollHeight);
    tas.forEach((t, i) => {
      t.style.height = `${Math.max(40, hs[i] + 2)}px`;
    });
    if (cur) mark(cur.id);
  }
  $("#filter").onchange = refresh;
  window.addEventListener("beforeunload", (e) => {
    if (pend.size > 0) {
      e.preventDefault();
      e.returnValue = "";
    }
  });
  $("#replaceAll").onclick = async () => {
    const f = $("#find").value;
    if (!f) return;
    const mc = $("#matchCase").checked,
      re = new RegExp(f.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), mc ? "g" : "gi");
    let n = 0;
    for (const l of S.lines) {
      const t = l.text.replace(re, () => $("#repl").value);
      if (t !== l.text) {
        queue(l.id, { text: t });
        l.text = t;
        n++;
      }
    }
    $("#replMsg").textContent = n ? `Changed ${n} line${n > 1 ? "s" : ""}` : "Nothing found";
    renderLines();
    await flush();
  };

  const player = $("#player");
  function mark(id) {
    for (const e of document.querySelectorAll(".line.playing")) e.classList.remove("playing");
    document.querySelector(`[data-id="${id}"]`)?.classList.add("playing");
  }
  function playLine(id) {
    const l = S.lines.find((x) => x.id === id);
    if (l) playRange(l);
  }
  function renderBar() {
    const r = cur,
      bar = $("#playbar");
    bar.classList.toggle("hide", !r);
    if (!r) return;
    const who = r.row ? rec(r.rec) : spk(r.spk),
      v = shown(),
      i = v.findIndex((x) => x.id === r.id);
    $("#pbWho").textContent = who ? who.name : "?";
    $("#pbWho").title = who ? who.name : "";
    $("#pbDot").style.background = r.row ? rowColor(r) : col(r.spk);
    $("#pbTime").textContent = `${fmt(r.start)} – ${fmt(r.end)}`;
    $("#pbText").textContent = r.row ? "Missed speech" : r.text;
    $("#pbPrev").disabled = i <= 0;
    $("#pbNext").disabled = i < 0 || i >= v.length - 1;
    bar.dataset.state = player.paused ? "paused" : "playing";
  }
  function step(d) {
    const v = shown(),
      nx = v[v.findIndex((x) => x.id === cur?.id) + d];
    if (!nx) return;
    playRange(nx);
    document
      .querySelector(`[data-id="${nx.id}"]`)
      ?.scrollIntoView({ block: "center", behavior: "smooth" });
  }
  function playRange(r) {
    cur = r;
    mark(r.id);
    renderBar();
    $("#pbBar").style.width = "0";
    const url = `/audio/${r.rec}`,
      go = () => {
        player.currentTime = Math.max(0, r.start - PAD_B);
        player.playbackRate = +$("#rate").value;
        player.play().catch((e) => {
          if (e.name === "AbortError") return;
          halt();
          tell(
            `The browser could not play this audio: ${e.message}\nTry converting the file to WAV or MP3.`,
          );
        });
        clearInterval(watch);
        watch = setInterval(check, 40);
      };
    if (!player.src.endsWith(url)) {
      player.src = url;
      player.addEventListener("loadedmetadata", go, { once: true });
      player.load();
    } else go();
  }
  function check() {
    const r = cur;
    if (!r || player.paused) {
      if (!r) clearInterval(watch);
      return;
    }
    const from = Math.max(0, r.start - PAD_B),
      frac = (player.currentTime - from) / (r.end + PAD_A - from);
    $("#pbBar").style.width = `${Math.min(1, Math.max(0, frac)) * 100}%`;
    if (player.currentTime >= r.end + PAD_A) {
      if ($("#loop").checked) {
        player.currentTime = Math.max(0, r.start - PAD_B);
        return;
      }
      const v = visible(r.id),
        i = v.findIndex((x) => x.id === r.id);
      if ($("#auto").checked && !r.row && !r.sample && v[i + 1]) {
        playLine(v[i + 1].id);
        document
          .querySelector(`[data-id="${v[i + 1].id}"]`)
          ?.scrollIntoView({ block: "center", behavior: "smooth" });
      } else halt();
    }
  }
  function halt() {
    player.pause();
    clearInterval(watch);
    for (const e of document.querySelectorAll(".line.playing")) e.classList.remove("playing");
    cur = null;
    renderBar();
  }
  // the server cannot delete a file on Windows while the player still reads it
  function releaseAudio() {
    halt();
    player.removeAttribute("src");
    player.load();
  }
  $("#review").ontoggle = () => {
    if ($("#review").open) $("#newTag").hidden = true;
  };
  $("#pbStop").onclick = halt;
  $("#pbPrev").onclick = () => step(-1);
  $("#pbNext").onclick = () => step(1);
  $("#pbPlay").onclick = () => (player.paused ? player.play() : player.pause());
  player.addEventListener("play", renderBar);
  player.addEventListener("pause", renderBar);
  $("#rate").onchange = () => {
    player.playbackRate = +$("#rate").value;
  };
  document.addEventListener("keydown", (e) => {
    // Escape in an open select only closes it
    if (e.key === "Escape" && !e.target.closest?.("select")) halt();
  });

  $("#reset").onclick = async () => {
    const stays = [];
    if (S.kept_audio)
      stays.push(" Older audio copies that are not on this page stay in ", code(S.kept_audio), ".");
    if (S.kept_projects)
      stays.push(
        " Old project files (",
        code("project.broken-*.json"),
        "), which can contain a transcript, stay in ",
        code(S.kept_projects),
        ".",
      );
    const what = stays.length
      ? [
          "Delete the transcripts and the audio copies of the recordings on this page, and start over? Your original files are not touched.",
          ...stays,
        ]
      : "Delete all audio copies and transcripts in this program and start over? Your original files are not touched.";
    if (await ask(what, { ok: "Start over" })) {
      try {
        releaseAudio();
        const reply = await api("/api/reset", {});
        clearTimeout(saveT);
        while (saving) await saving; // or its failure sets the label and the retry again
        clearTimeout(saveT);
        pend.clear(); // a new project uses the same Line ids again
        saveState("", "");
        $("#jobEnd").textContent = "";
        await refresh();
        if (reply.left) await tellLeft(reply.left);
      } catch (e) {
        tell(e.message);
      }
    }
  };
  async function refresh() {
    await flush();
    let before;
    do {
      before = saves;
      S = await loadState();
    } while (before !== saves); // a save confirmed during the load can be missing from it
    applyPending();
    for (const r of S.recordings) if (linesIn(r.id) && !picks.has(r.id)) picks.set(r.id, false); // already has a transcript: do not redo by default
    for (const map of [picks, modeWas]) for (const k of map.keys()) if (!rec(k)) map.delete(k);
    const key = focusedKey(),
      playing = cur && !cur.row && S.lines.find((l) => l.id === cur.id);
    if (playing) Object.assign(cur, playing);
    renderEnv();
    renderPeople();
    renderCheck();
    renderLines();
    renderSteps();
    renderBar();
    focusKey(key);
  }
  for (let i = 0; i < 40; i++)
    $("#wave").append(
      el("i", {
        style: `--h:${20 + 80 * Math.abs(Math.sin(i * 0.9) * Math.cos(i * 0.31))}%;--i:${i}`,
      }),
    );
  refresh()
    .finally(() => document.body.classList.add("ready"))
    .then(pollInstalls)
    .then(() =>
      api("/api/status").then((j) => {
        if (j?.running) poll();
      }),
    );
})();
