/* Runs in the user-selected, signed-in JWXT tab. Only schedule data is returned. */
async function readTimetable(term, monday, requested = "") {
  const origin = "https://jwxt.ysu.edu.cn";
  if (location.origin !== origin) return {error: "请切换到已登录的燕大本科教务页面。"};
  const base = "/jwapp/sys/";
  const dayMs = 86400000;
  const campusApp = "74506a67ea1c4bf3bb54eefa6e196779";

  async function openApp(id) {
    const page = await fetch(base + "emaphome/appShow.do?id=" + id, {
      mode: "same-origin", credentials: "same-origin", signal: AbortSignal.timeout(12000)
    });
    if (!page.ok) throw new Error("教务会话已失效或没有课表权限，请重新登录。");
  }

  async function readRows(path, values = {}) {
    const response = await fetch(base + path + ".do", {
      method: "POST", mode: "same-origin", credentials: "same-origin",
      headers: {"Accept": "application/json", "X-Requested-With": "XMLHttpRequest"},
      body: new URLSearchParams(values), signal: AbortSignal.timeout(12000)
    });
    if (!response.ok) throw new Error("教务请求失败，请重新登录后重试。");
    const json = await response.json();
    const name = path.split("/").at(-1);
    const node = json.datas?.[name];
    const rows = Array.isArray(node) ? node : node?.rows;
    if (String(json.code) !== "0" || !Array.isArray(rows)) {
      throw new Error("未取得课表数据。请在教务中打开「我的课表」后重试。");
    }
    return rows;
  }

  function dateText(value) {
    const bits = /^([0-9]{4})-?([0-9]{2})-?([0-9]{2})(?:$|[ T])/.exec(String(value ?? ""));
    return bits ? bits.slice(1).join("-") : "";
  }

  function startTime(value) {
    const parts = /^(\d{1,2}):?(\d{2})(?::?\d{2})?$/.exec(String(value ?? "").trim());
    if (!parts || Number(parts[1]) > 23 || Number(parts[2]) > 59) return "";
    return parts[1].padStart(2, "0") + ":" + parts[2];
  }

  function selectedCampusSchedule() {
    if (!String(location.pathname ?? "").startsWith(base + "kcbcx/")) return null;
    const pages = [document];
    for (let i = 0; i < pages.length && i < 8; i++) {
      for (const frame of pages[i].querySelectorAll?.("iframe") || []) {
        if (frame.contentDocument?.body && frame.getClientRects().length) {
          pages.push(frame.contentDocument);
        }
      }
    }
    const text = pages.map(page => page.body?.innerText || "").join("\n");
    const lines = text.split(/\r?\n/).map(line => line.trim());
    const academicYear = text.match(/(\d{4})[-–－](\d{4})\s*学年\s*(秋|春|夏)季?学期/);
    const pageTerm = academicYear ? (
      academicYear[1] + "-" + academicYear[2] + "-" + {秋: 1, 春: 2, 夏: 3}[academicYear[3]]
    ) : "";
    const field = pattern => lines.map(line => line.match(pattern)?.[1]).find(value => value) || "";
    if (/^#\/bjkcb(?:[/?]|$)/.test(location.hash)) {
      const selected = text.match(/(?<!上课)班级\s*[：:]\s*([^\r\n]{1,96}?)\s*[(（]\s*([A-Za-z0-9._-]+)\s*[)）]/);
      if (requested) return {pageTerm, id: "", kind: "class", name: requested};
      if (!selected || !selected[1].trim()) {
        throw new Error("请先在全校课表查询中打开一个班级的课表，或在扩展中填写班名或编号。");
      }
      const department = field(/^院系(?:名称)?\s*[：:]\s*(.+)$/);
      return {
        pageTerm, id: selected[2], kind: "class",
        name: [department, selected[1].trim()].filter(Boolean).join(" · "),
      };
    }
    if (/^#\/jskcb(?:[/?]|$)/.test(location.hash)) {
      const name = requested || field(/^教室(?:名称)?\s*[：:]\s*(.+)$/) || field(/^(.+?)\s*课表查看(?:\s|$)/);
      if (!name) throw new Error("请先在全校课表查询中打开一个教室的课表。");
      return {
        pageTerm, name, kind: "room",
        id: requested ? "" : field(/^教室(?:代码|编号)\s*[：:]\s*([A-Za-z0-9._-]+)$/),
        campus: requested ? "" : field(/^(?:教学)?校区(?:名称)?\s*[：:]\s*(.+)$/),
      };
    }
    throw new Error("请从全校课表查询中进入「班级课程表」或「教室课程表」。");
  }

  async function campusRows(selection, academicTerm) {
    await openApp(campusApp);
    const payload = {XNXQDM: academicTerm};
    if (selection.kind === "class") {
      if (!selection.id) {
        const value = text => String(text ?? "").normalize("NFKC").replace(/\s+/g, "").toLowerCase();
        const query = value(selection.name);
        const matches = new Map();
        for (let page = 1; page <= 5; page++) {
          const rows = await readRows("kcbcx/modules/bjkcb/bjcx", {
            XNXQDM: academicTerm, SFSY: "1", "*order": "-NJ,+YXPX,+ZYPX,+PX",
            pageSize: "1000", pageNumber: String(page),
          });
          for (const row of rows) {
            const id = String(row.BJDM || "");
            if (id && (value(id) === query || value(row.BJMC) === query)) matches.set(id, row);
          }
          if (rows.length < 1000) break;
        }
        if (matches.size !== 1) throw new Error("未能唯一找到该班，请填写教务中的完整班名或班级编号。");
        const [id, row] = matches.entries().next().value;
        selection.id = id;
        selection.name = [row.YXDM_DISPLAY, row.BJMC || id].filter(Boolean).join(" · ");
      }
      payload.BJDM = selection.id;
      return readRows("kcbcx/KbcxController/querybjkb", {requestParamStr: JSON.stringify(payload)});
    }
    if (!selection.id) {
      const matches = await readRows("kcbcx/modules/jskcb/jscx", {
        XNXQDM: academicTerm, pageSize: "100", pageNumber: "1",
        querySetting: JSON.stringify([{name: "JASMC", builder: "equal", linkOpt: "AND", value: selection.name}]),
      });
      const rooms = matches.filter(room => String(room.JASMC ?? "").trim() === selection.name &&
        (!selection.campus || String(room.XXXQDM_DISPLAY ?? "").trim() === selection.campus));
      const codes = [...new Set(rooms.map(room => String(room.JASDM ?? "")).filter(Boolean))];
      if (codes.length !== 1) throw new Error("未能唯一识别所选教室，请在教务里核对教室名称和校区。");
      selection.id = codes[0];
    }
    payload.JASDM = selection.id;
    return readRows("kcbcx/KbcxController/queryjaskb", {requestParamStr: JSON.stringify(payload)});
  }

  try {
    const selection = selectedCampusSchedule();
    term ||= selection?.pageTerm || "";
    if (!term) {
      try {
        await openApp("b5f84a8ed330481ca1efd1753d95a504");
        const current = await readRows("studentWdksapApp/modules/wdksap/dqxnxq");
        term = String(current[0]?.DM ?? "");
      } catch {
        throw new Error("未取得当前学期，请确认已登录或手动填写学期。");
      }
    }
    if (!/^\d{4}-\d{4}-[123]$/.test(term)) throw new Error("未取得当前学期，请手动填写学期。");
    await openApp("377b6493556d4f0b86d116ca00cd1b6e");
    if (!monday) {
      const dates = await readRows("wdkb/modules/xskcb/cxxljc", {XN: term.slice(0, -2), XQ: term.at(-1)});
      monday = dateText(dates[0]?.XQKSRQ);
    }
    const first = new Date(monday + "T00:00:00Z");
    if (!monday || Number.isNaN(first.valueOf()) || first.getUTCDay() !== 1 || first.toISOString().slice(0, 10) !== monday) {
      throw new Error("请按校历填写第 1 周周一的日期。");
    }
    const periods = await readRows("wdkb/modules/jshkcb/jc");
    const classes = selection ? await campusRows(selection, term)
      : await readRows("wdkb/modules/xskcb/cxxszhxqkb", {XNXQDM: term});
    const times = new Map(periods.map(period => [Number(period.DM || period.PX), startTime(period.KSSJ)]));
    const lessons = [];
    for (const row of classes) {
      const title = String(row.KCM ?? "").trim();
      const day = Number(row.SKXQ || row.XQ);
      const weeks = String(row.SKZC ?? "");
      if (!row.KSJC && !weeks) continue; // Unscheduled course.
      const time = times.get(Number(row.KSJC));
      if (!title || !Number.isInteger(day) || day < 1 || day > 7 || !time || !/^[01]{1,60}$/.test(weeks)) {
        throw new Error("有课程的周次、星期或节次无法识别，请核对教务课表。");
      }
      for (let week = 0; week < weeks.length; week++) {
        if (weeks[week] !== "1") continue;
        const date = new Date(first.valueOf() + (week * 7 + day - 1) * dayMs);
        lessons.push({
          start: date.toISOString().slice(0, 10) + "T" + time,
          title,
          room: String(row.JASMC ?? "")
        });
        if (lessons.length > 4096) throw new Error("课表条目过多，请选择单个学期。");
      }
    }
    if (!lessons.length) throw new Error("该学期没有读到已排课课程。");
    const result = {format: "clocklink-ysu-1", term, lessons};
    if (selection) result.scope = {kind: selection.kind, name: selection.name};
    return result;
  } catch (error) {
    return {error: error instanceof TypeError || error instanceof SyntaxError ?
      "教务页面未返回课表。请重新打开要导入的课表并确认登录。" : error.message};
  }
}

const form = document.getElementById("timetable");
const read = document.getElementById("read");
const copy = document.getElementById("copy");
const status = document.getElementById("status");
const target = document.getElementById("campus-target");
let schedule = null;

chrome.tabs.query({active: true, currentWindow: true}).then(([tab]) => {
  document.getElementById("campus-target-row").hidden =
    !tab?.url?.startsWith("https://jwxt.ysu.edu.cn/jwapp/sys/kcbcx/");
});

function report(text, error = false) {
  status.textContent = text;
  status.dataset.error = String(error);
}

form.onsubmit = async event => {
  event.preventDefault();
  read.disabled = copy.disabled = true;
  schedule = null;
  report("正在读取教务课表…");
  try {
    const [tab] = await chrome.tabs.query({active: true, currentWindow: true});
    if (!tab?.url || !tab.url.startsWith("https://jwxt.ysu.edu.cn/")) {
      throw new Error("请切换到已登录的燕大本科教务页面。");
    }
    const [{result}] = await chrome.scripting.executeScript({
      target: {tabId: tab.id}, func: readTimetable,
      args: [document.getElementById("term").value.trim(), document.getElementById("monday").value, target.value.trim()]
    });
    if (result?.error || !result?.lessons) throw new Error(result?.error || "未取得课表。");
    schedule = JSON.stringify(result);
    copy.disabled = false;
    const source = result.scope ? result.scope.name + " · " : "";
    report(source + result.term + " · " + result.lessons.length + " 次课。点击「复制课表」。");
  } catch (error) {
    report(error.message, true);
  } finally {
    read.disabled = false;
  }
};

copy.onclick = async () => {
  try {
    await navigator.clipboard.writeText(schedule);
    report("已复制。回到仪表台，选择「燕山大学教务」后粘贴。");
  } catch {
    report("复制失败。请检查浏览器剪贴板权限后重试。", true);
  }
};
