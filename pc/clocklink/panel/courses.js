(() => {
  const dialog = $("courses-dialog");
  const source = $("course-source");
  const lead = $("course-lead");
  const preview = $("course-lessons");
  const submit = $("course-import-button");
  const actions = {url: "联网导入", ysu: "导入燕大课表", file: "导入文件"};
  const timeFormat = new Intl.DateTimeFormat("zh-CN", {
    timeZone: "Asia/Shanghai", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", hourCycle: "h23"
  });
  let stored = {source: null, lessons: [], lead: 10};
  let importing = false;
  let syncing = false;
  let previousResult = "";

  function message(text, error = false) {
    $("course-message").textContent = text;
    $("course-message").dataset.error = String(error);
  }

  function renderLessons() {
    const minutes = lead.valueAsNumber;
    const now = Date.now();
    const rows = [];
    for (const lesson of stored.lessons) {
      const start = new Date(lesson.start + "+08:00");
      if (start.getTime() + 60_000 <= now) continue;
      const row = document.createElement("li");
      const name = document.createElement("span");
      name.className = "course-name";
      name.textContent = lesson.title;
      const date = document.createElement("time");
      date.dateTime = lesson.start + "+08:00";
      date.textContent = timeFormat.format(start);
      const detail = document.createElement("small");
      const reminder = start.getTime() - minutes * 60_000;
      const hint = lead.validity.valid
        ? (reminder > now ? "提醒 " + timeFormat.format(reminder) : "已过提醒时间")
        : "";
      detail.textContent = [lesson.room, hint].filter(Boolean).join(" · ");
      row.append(name, date, detail);
      rows.push(row);
    }
    preview.replaceChildren(...rows);
    $("course-summary").textContent = stored.source
      ? `${stored.source} · ${rows.length} 节待上`
      : "尚未导入课表";
  }

  function renderCourseControls(usable) {
    const supported = state.info?.SCHED === "1";
    const count = state.course_count;
    const busy = syncing || state.busy === "course_schedule";
    submit.disabled = source.disabled = importing || busy;
    lead.disabled = busy;
    $("course-brief").textContent = state.control?.ring === 3 ? "正在响铃" :
      count ? `板上 ${count} 个提醒` : "导入课表";
    $("course-device").textContent = state.status !== "online" ? "连接板卡后可下载提醒。时间以北京时间为准。" :
      !supported ? "需要课表版固件和可用的 W25Q16。时间以北京时间为准。" :
      count == null ? "板上提醒数量暂未读到。时间以北京时间为准。" :
      `板上已保存 ${count} 个课表提醒。${state.mode === "demo" ? "当前为模拟设备。" : "时间以北京时间为准。"}`;
    $("course-sync").disabled = !usable || !supported || !stored.lessons.length || busy || importing;
    $("course-clear").disabled = !usable || !supported || count === 0 || busy;
    const result = state.result?.action === "course_schedule" ? JSON.stringify(state.result) : "";
    if (result && result !== previousResult) message(state.result.text, !state.result.ok);
    previousResult = result;
  }

  function showSource() {
    for (const group of dialog.querySelectorAll("[data-course-source]")) {
      const active = group.dataset.courseSource === source.value;
      group.hidden = !active;
      const field = group.querySelector("input, textarea");
      field.disabled = !active;
      field.required = active;
      if (active) animateIfAllowed(group, [{opacity: .72, transform: "translateY(5px)"},
        {opacity: 1, transform: "translateY(0)"}], {duration: 260, easing: "ease-out"});
    }
    submit.textContent = actions[source.value];
  }

  $("open-courses").onclick = async () => {
    dialog.showModal();
    message("");
    try {
      const response = await api("/api/courses");
      stored = await response.json();
      lead.value = stored.lead;
      renderLessons();
    } catch (error) {
      message(error.message, true);
    }
    renderControls();
  };
  source.onchange = showSource;
  lead.oninput = renderLessons;
  $("course-import").onsubmit = async event => {
    event.preventDefault();
    if (submit.disabled) return;
    importing = true;
    renderControls();
    message("正在导入课表…");
    try {
      const kind = source.value;
      const payload = {kind};
      if (kind === "url") {
        payload.url = $("course-url").value.trim();
      } else if (kind === "file") {
        const file = $("course-file").files[0];
        if (!file || file.size > 512 * 1024) throw new Error("请选择不超过 512 KiB 的 .ics 文件。");
        payload.calendar = await file.text();
      } else {
        try {
          payload.schedule = JSON.parse($("course-ysu").value.trim());
        } catch {
          throw new Error("请粘贴扩展复制的完整课表。");
        }
      }
      const response = await api("/api/courses/import", payload, 30_000);
      stored = await response.json();
      $("course-ysu").value = "";
      renderLessons();
      animateIfAllowed(preview, [{opacity: .72, transform: "translateY(5px)"},
        {opacity: 1, transform: "translateY(0)"}], {duration: 260, easing: "ease-out"});
      message("课表已保存到本机。核对时间后可下载到板卡。");
    } catch (error) {
      message(error.message, true);
    } finally {
      importing = false;
      renderControls();
    }
  };

  async function syncCourses(clear) {
    if (syncing || (!clear && !lead.reportValidity())) return;
    if (clear && !window.confirm("清除板卡上的全部课表提醒？")) return;
    syncing = true;
    renderControls();
    message(clear ? "正在清除板卡课表…" : "正在写入板卡并回读核对…");
    try {
      await api("/api/courses/sync", clear ? {clear: true} : {lead: lead.valueAsNumber});
      state = {...state, busy: "course_schedule", result: null};
    } catch (error) {
      message(error.message, true);
    } finally {
      syncing = false;
      renderControls();
    }
  }
  $("course-sync").onclick = () => syncCourses(false);
  $("course-clear").onclick = () => syncCourses(true);
  globalThis.ClockLinkCourses = {renderControls: renderCourseControls};
})();
