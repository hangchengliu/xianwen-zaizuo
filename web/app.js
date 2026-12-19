(function () {
  const DEMO = window.XWZZ_DEMO;
  const SPECIFICITY = [
    "最近", "上次", "上一次", "那次", "当时", "上周", "上个月", "昨天", "前天",
    "什么时候", "具体", "怎么做", "怎么处理", "怎么发生", "花了", "多久", "多少钱",
    "成本", "几次", "哪里", "哪个", "用什么", "什么渠道", "过程", "经历",
  ];
  const HINTS = ["吗", "呢", "什么", "怎么", "哪", "多少", "几", "谁", "为什么", "有没有"];

  const state = {
    mode: "dali",
    panel: "workbench",
    source: "replay",
    rounds: [],
    liveMessages: [],
    notes: null,
    replayToken: 0,
  };

  const $ = (id) => document.getElementById(id);
  const modeData = () => DEMO[state.mode];

  function setMode(mode) {
    state.mode = mode;
    document.querySelectorAll(".mode-btn").forEach((btn) => {
      const on = btn.dataset.mode === mode;
      btn.classList.toggle("is-active", on);
      btn.setAttribute("aria-selected", on ? "true" : "false");
    });
    $("mode-banner").textContent = modeData().banner + " · " + modeData().event;
    $("workbench-lead").textContent =
      mode === "dali"
        ? "大理站默认四类对象。先回放样例，或切换到现场接口。"
        : "HackFlows 通用版可自选画像。先回放硬件/SaaS 样例，或切换到现场接口。";
    fillPersonas();
    $("idea-input").value = modeData().idea;
    resetWorkbench(false);
    renderBoard();
    renderGuardrails();
    renderRedteam();
  }

  function fillPersonas() {
    const select = $("persona-select");
    select.innerHTML = "";
    modeData().personas.forEach((persona) => {
      const opt = document.createElement("option");
      opt.value = persona.id;
      opt.textContent = persona.label;
      select.appendChild(opt);
    });
    $("custom-persona-wrap").hidden = true;
  }

  function currentPersona() {
    const value = $("persona-select").value;
    if (value === "__custom__") {
      return ($("custom-persona").value || "").trim();
    }
    return value;
  }

  function setPanel(name) {
    state.panel = name;
    document.querySelectorAll(".tab").forEach((tab) => {
      tab.classList.toggle("is-active", tab.dataset.panel === name);
    });
    document.querySelectorAll(".panel").forEach((panel) => {
      panel.classList.toggle("is-active", panel.id === "panel-" + name);
    });
  }

  function resetWorkbench(clearIdea) {
    state.replayToken += 1;
    state.rounds = [];
    state.liveMessages = [];
    state.notes = null;
    $("transcript").innerHTML = "";
    $("notes-card").hidden = true;
    $("answer-form").hidden = true;
    $("workbench-status").textContent = "";
    $("replay-badge").hidden = state.source !== "replay";
    if (clearIdea) $("idea-input").value = modeData().idea;
  }

  function addTurn(question, answer) {
    const item = document.createElement("li");
    item.className = "turn";
    item.innerHTML =
      "<strong>AI 访谈员</strong><p></p><strong>受访者</strong><p></p>";
    item.querySelectorAll("p")[0].textContent = question;
    item.querySelectorAll("p")[1].textContent = answer || "（等待录入）";
    $("transcript").appendChild(item);
    return item;
  }

  function renderNotes(notes) {
    const body = $("notes-body");
    body.innerHTML = "";
    const blocks = [
      ["原话", notes.quotes.map((q) => "「" + q + "」")],
      ["需求", notes.needs],
      ["待验证假设", notes.hypotheses],
      ["建议", ["方向：" + notes.decision, "理由：" + notes.reason]],
    ];
    blocks.forEach(([title, items]) => {
      const h = document.createElement("h4");
      h.textContent = title;
      body.appendChild(h);
      items.forEach((text) => {
        const p = document.createElement("p");
        p.className = title === "原话" ? "quote" : "";
        p.textContent = text;
        body.appendChild(p);
      });
    });
    if (notes.rejected && notes.rejected.length) {
      const h = document.createElement("h4");
      h.textContent = "未通过原话校验（已移除）";
      body.appendChild(h);
      notes.rejected.forEach((text) => {
        const p = document.createElement("p");
        p.textContent = text;
        body.appendChild(p);
      });
    }
    $("notes-card").hidden = false;
  }

  function pickReplaySession() {
    const persona = currentPersona();
    const sessions = modeData().sessions;
    return sessions.find((s) => s.persona === persona) || sessions[0];
  }

  async function startReplay() {
    const token = state.replayToken;
    const session = pickReplaySession();
    $("idea-input").value = session.idea;
    $("workbench-status").textContent = "正在回放样例（demo replay，不是真实访谈）…";
    for (const round of session.rounds) {
      if (token !== state.replayToken) return;
      addTurn(round.q, round.a);
      await wait(180);
    }
    if (token !== state.replayToken) return;
    state.rounds = session.rounds.map((r) => ({ q: r.q, a: r.a }));
    renderNotes({
      quotes: session.quotes,
      needs: session.needs,
      hypotheses: session.hypotheses,
      decision: session.decision,
      reason: session.reason,
      rejected: session.rejectedQuotes,
    });
    $("workbench-status").textContent = "回放结束。可切换到假设看板、护栏检查器和红队复核。";
  }

  function wait(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  function checkQuestion(text) {
    const qCount = (text.match(/[？?]/g) || []).length;
    const reasons = [];
    if (qCount > 1) reasons.push("一次只能问一个问题（检测到 " + qCount + " 个问号）");
    if (!SPECIFICITY.some((kw) => text.includes(kw))) {
      reasons.push("未包含对最近一次经历、具体做法或时间/金钱代价的追问");
    }
    if (qCount === 0 && !HINTS.some((h) => text.includes(h))) {
      reasons.push("未检测到明确提问句");
    }
    return reasons;
  }

  function normalize(text) {
    return (text || "").toLowerCase().replace(/[\s\p{P}\p{S}]/gu, "");
  }

  function verifyQuotes(quotes, answers) {
    const norms = answers.map(normalize).filter(Boolean);
    const verified = [];
    const rejected = [];
    quotes.forEach((quote) => {
      const n = normalize(quote);
      if (n && norms.some((a) => a.includes(n))) verified.push(quote);
      else rejected.push(quote);
    });
    return { verified, rejected };
  }

  function liveConfig() {
    return {
      base: $("live-base").value.trim().replace(/\/$/, ""),
      model: $("live-model").value.trim(),
      key: $("live-key").value.trim(),
    };
  }

  async function chat(messages) {
    const cfg = liveConfig();
    if (!cfg.base || !cfg.model || !cfg.key) {
      throw new Error("请填写接口地址、模型名和密钥。");
    }
    sessionStorage.setItem("xwzz-live", JSON.stringify({ base: cfg.base, model: cfg.model }));
    const endpoint = cfg.base.endsWith("/chat/completions")
      ? cfg.base
      : cfg.base + "/chat/completions";
    const resp = await fetch(endpoint, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: "Bearer " + cfg.key,
      },
      body: JSON.stringify({ model: cfg.model, messages, temperature: 0.4 }),
    });
    if (!resp.ok) {
      throw new Error("接口返回 HTTP " + resp.status + "。若是跨域失败，请改用命令行。");
    }
    const data = await resp.json();
    const content = (((data.choices || [])[0] || {}).message || {}).content || "";
    if (!content.trim()) throw new Error("模型返回了空内容。");
    return content.trim();
  }

  function interviewerSystemPrompt(idea, persona) {
    const scene =
      state.mode === "dali"
        ? "本次调研锚定大理场景，追问必须落在大理的真实生活或经营里。"
        : "本次调研没有地域限定。未来承诺必须退回到已经发生的事实。";
    return (
      "你是先问再做的调研访谈员，不是销售。一次只问一个简体中文问题，必须追问最近一次真实经历、具体做法或时间金钱代价。\n" +
      "想法：" + idea + "\n对象：" + persona + "\n" + scene + "\n只输出下一句提问。"
    );
  }

  async function askLiveQuestion() {
    $("workbench-status").textContent = "正在生成下一问…";
    let question = await chat(state.liveMessages);
    let reasons = checkQuestion(question);
    if (reasons.length) {
      state.liveMessages.push({ role: "assistant", content: question });
      state.liveMessages.push({
        role: "user",
        content:
          "刚才的提问未通过检查（" + reasons.join("；") + "）。请重写为一句追问最近一次经历的问题。",
      });
      question = await chat(state.liveMessages);
      reasons = checkQuestion(question);
    }
    state.liveMessages.push({ role: "assistant", content: question });
    const item = addTurn(question, "");
    $("answer-form").hidden = false;
    $("answer-input").focus();
    $("workbench-status").textContent = reasons.length
      ? "护栏仍提示：" + reasons.join("；")
      : "请录入受访者原话。";
    return item;
  }

  async function finishLive() {
    $("answer-form").hidden = true;
    $("workbench-status").textContent = "正在整理四栏纪要…";
    const transcript = state.rounds
      .map((r, i) => "第 " + (i + 1) + " 轮\nAI 访谈员：" + r.q + "\n受访者：" + r.a)
      .join("\n");
    const raw = await chat([
      {
        role: "system",
        content:
          '只输出 JSON：{"quotes":[],"needs":[],"hypotheses":[],"recommendation":{"decision":"继续","reason":""}}。quotes 必须一字不改摘自受访者。',
      },
      { role: "user", content: transcript },
    ]);
    let parsed;
    try {
      parsed = JSON.parse(raw.replace(/^```json|```$/g, "").trim());
    } catch (err) {
      $("workbench-status").textContent = "纪要不是合法 JSON，请改用命令行复查。原始输出已保留在状态栏下方。";
      renderNotes({
        quotes: [],
        needs: [raw],
        hypotheses: [],
        decision: "修改",
        reason: "网页现场模式未能解析纪要。",
        rejected: [],
      });
      return;
    }
    const answers = state.rounds.map((r) => r.a);
    const checked = verifyQuotes(parsed.quotes || [], answers);
    renderNotes({
      quotes: checked.verified,
      needs: parsed.needs || [],
      hypotheses: parsed.hypotheses || [],
      decision: (parsed.recommendation || {}).decision || "修改",
      reason: (parsed.recommendation || {}).reason || "",
      rejected: checked.rejected,
    });
    $("workbench-status").textContent =
      "现场纪要已生成。原话校验通过 " +
      checked.verified.length +
      " 条，移除 " +
      checked.rejected.length +
      " 条。";
  }

  function renderBoard() {
    const sessions = modeData().sessions;
    const quoteCount = sessions.reduce((n, s) => n + s.quotes.length, 0);
    const decisions = sessions.map((s) => s.decision);
    const summary =
      decisions.every((d) => d === "继续") ? "继续 / Continue" : "修改 / Pivot";
    $("board-summary").innerHTML =
      stat("样例场次", sessions.length) +
      stat("通过校验的原话", quoteCount) +
      stat("汇总建议", summary) +
      stat("证据强度", sessions.length >= 2 ? "中" : "低");

    const painMap = {};
    sessions.forEach((session) => {
      session.needs.forEach((need) => {
        const key = need.replace("[归纳] ", "");
        if (!painMap[key]) painMap[key] = { sessions: 0, quotes: [] };
        painMap[key].sessions += 1;
        session.quotes.forEach((q) => painMap[key].quotes.push(q));
      });
    });
    $("board-pains").innerHTML = Object.keys(painMap)
      .map((label) => {
        const item = painMap[label];
        return (
          "<p><strong>" +
          label +
          "</strong><br />" +
          item.sessions +
          " 场提到 · 支撑原话 " +
          item.quotes.length +
          " 条</p>"
        );
      })
      .join("");

    const hypMap = {};
    sessions.forEach((session) => {
      session.hypotheses.forEach((hyp) => {
        if (!hypMap[hyp]) hypMap[hyp] = 0;
        hypMap[hyp] += 1;
      });
    });
    $("board-hyps").innerHTML = Object.keys(hypMap)
      .map((label) => {
        const count = hypMap[label];
        const status = count >= 2 ? "confirmed" : "unverified";
        const text = count >= 2 ? "已证实" : "待验证";
        return (
          "<p><span class='pill " +
          status +
          "'>" +
          text +
          "</span> " +
          label +
          "（" +
          count +
          " 场提出）</p>"
        );
      })
      .join("");
  }

  function stat(label, value) {
    return "<div class='stat'><b>" + value + "</b>" + label + "</div>";
  }

  function renderGuardrails() {
    const g = modeData().guardrails;
    $("guardrail-stats").innerHTML =
      stat("提问检查", g.questionChecks) +
      stat("触发重问", g.retries) +
      stat("原话通过", g.quotesVerified) +
      stat("原话移除", g.quotesRejected);
    $("guardrail-examples").innerHTML = g.examples
      .map((ex) => {
        if (ex.removed) {
          return (
            "<article class='card example'><h3>" +
            ex.title +
            "</h3><p class='before'>移除：「" +
            ex.removed +
            "」</p><p class='after'>保留：「" +
            ex.kept +
            "」</p></article>"
          );
        }
        return (
          "<article class='card example'><h3>" +
          ex.title +
          "</h3><p class='before'>拦截前：「" +
          ex.before +
          "」</p><p>原因：" +
          ex.reasons.join("；") +
          "</p><p class='after'>重写后：「" +
          ex.after +
          "」</p></article>"
        );
      })
      .join("");
  }

  function renderRedteam() {
    const rt = modeData().redteam;
    const assumptions = rt.assumptions
      .map(
        (item) =>
          "<article class='card'><h3>#" +
          item.rank +
          " " +
          item.assumption +
          "</h3><p>最便宜的证伪实验：" +
          item.test +
          "</p><p>证伪判据：" +
          item.kill +
          "</p><p>成本 / 耗时：" +
          item.cost +
          " / " +
          item.time +
          "</p></article>"
      )
      .join("");
    $("redteam-body").innerHTML =
      "<div class='summary-strip'>" +
      stat("复核模型", rt.model) +
      stat("红队建议", rt.verdict) +
      "</div><p>" +
      rt.reason +
      "</p><div class='stack'>" +
      assumptions +
      "<article class='card'><h3>疑似诱导性提问</h3>" +
      rt.leading
        .map((q) => "<p>原问：「" + q.question + "」<br />问题：" + q.issue + "<br />改写：「" + q.rewrite + "」</p>")
        .join("") +
      "</article><article class='card'><h3>幸存者偏差</h3>" +
      rt.bias
        .map((b) => "<p><strong>" + b.risk + "</strong><br />缺席：" + b.missing + "<br />影响：" + b.why + "</p>")
        .join("") +
      "</article></div>";
  }

  document.querySelectorAll(".mode-btn").forEach((btn) => {
    btn.addEventListener("click", () => setMode(btn.dataset.mode));
  });
  document.querySelectorAll(".tab").forEach((tab) => {
    tab.addEventListener("click", () => setPanel(tab.dataset.panel));
  });
  $("persona-select").addEventListener("change", () => {
    $("custom-persona-wrap").hidden = $("persona-select").value !== "__custom__";
  });
  document.querySelectorAll("input[name=source]").forEach((input) => {
    input.addEventListener("change", () => {
      state.source = input.value;
      $("live-config").hidden = state.source !== "live";
      $("replay-badge").hidden = state.source !== "replay";
    });
  });
  $("reset-btn").addEventListener("click", () => resetWorkbench(true));
  $("setup-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const idea = $("idea-input").value.trim();
    const persona = currentPersona();
    if (!idea) return;
    if (!persona) {
      $("workbench-status").textContent = "请填写自定义画像。";
      return;
    }
    resetWorkbench(false);
    try {
      if (state.source === "replay") {
        await startReplay();
        return;
      }
      state.liveMessages = [
        { role: "system", content: interviewerSystemPrompt(idea, persona) },
        { role: "user", content: "请开始第 1 轮访谈。" },
      ];
      await askLiveQuestion();
    } catch (err) {
      $("workbench-status").textContent = String(err.message || err);
    }
  });
  $("answer-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const answer = $("answer-input").value.trim();
    if (!answer) return;
    const last = $("transcript").lastElementChild;
    if (last) last.querySelectorAll("p")[1].textContent = answer;
    const question = last ? last.querySelectorAll("p")[0].textContent : "";
    state.rounds.push({ q: question, a: answer });
    state.liveMessages.push({ role: "user", content: answer });
    $("answer-input").value = "";
    try {
      if (state.rounds.length >= 6) {
        await finishLive();
        return;
      }
      await askLiveQuestion();
    } catch (err) {
      $("workbench-status").textContent = String(err.message || err);
    }
  });
  $("end-btn").addEventListener("click", async () => {
    try {
      if (!state.rounds.length) {
        $("workbench-status").textContent = "还没有录入回答。";
        return;
      }
      await finishLive();
    } catch (err) {
      $("workbench-status").textContent = String(err.message || err);
    }
  });

  const saved = sessionStorage.getItem("xwzz-live");
  if (saved) {
    try {
      const cfg = JSON.parse(saved);
      $("live-base").value = cfg.base || "";
      $("live-model").value = cfg.model || "";
    } catch (err) {
      /* ignore */
    }
  }

  setMode("dali");
})();
