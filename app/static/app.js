// 验布热库清理前端：所有写入均走 API，日期一律 UTC 日。
const $ = (sel, root = document) => root.querySelector(sel);

async function api(path, options = {}) {
  const resp = await fetch(path, {
    headers: options.body instanceof FormData ? {} : { "Content-Type": "application/json" },
    ...options,
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    const err = new Error(data.error || `HTTP ${resp.status}`);
    err.details = data.details || {};
    err.status = resp.status;
    throw err;
  }
  return data;
}

function show(el, ok, text) {
  el.className = "result " + (ok ? "ok" : "err");
  el.textContent = text;
}

function fmt(n) {
  return n === null || n === undefined ? "—" : Number(n).toFixed(4);
}

function esc(v) {
  if (v === null || v === undefined || v === "") return '<span class="muted">不限</span>';
  return h(v);
}

function h(v) {
  return String(v)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

async function refreshMeta() {
  const meta = await api("/api/meta");
  $("#utc-today").textContent = `当前 UTC 日：${meta.utc_today} ｜ 已知机台：${meta.machines.join("、") || "—"} ｜ 已知布种：${meta.fabrics.join("、") || "—"}`;
}

// ------------------------------------------------------------ 1. 导入
async function refreshImports() {
  const rows = await api("/api/imports");
  $("#import-table tbody").innerHTML = rows
    .map((r) => `<tr><td>${h(r.day)}</td><td>${r.row_count}</td><td>${h(r.imported_at)}</td></tr>`)
    .join("");
}

$("#import-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const fd = new FormData(e.target);
  try {
    const r = await api("/api/imports", { method: "POST", body: fd });
    show($("#import-result"), true, `导入成功：${r.day}，${r.imported_rows} 行`);
    e.target.reset();
    await Promise.all([refreshImports(), refreshMeta(), refreshDetails()]);
  } catch (err) {
    show($("#import-result"), false, `导入失败：${err.message}` + detailText(err.details));
  }
});

// ------------------------------------------------------------ 2. 未封存明细与试机标记
const trialPending = new Set(); // 正在提交的行号，避免重复点击

async function refreshDetails() {
  const data = await api("/api/details");
  const box = $("#detail-days");
  if (!data.days.length) {
    box.innerHTML = '<p class="hint">当前没有未封存明细（尚未导入，或已全部封存）。</p>';
    return;
  }
  box.innerHTML = data.days
    .map((d) => {
      const rows = d.rows
        .map((r) => {
          const checked = r.is_trial ? "checked" : "";
          return `<tr class="${r.is_trial ? "warn-row" : ""}" data-row="${r.id}">
            <td>#${r.id}</td><td>${h(r.machine)}</td><td>${h(r.fabric)}</td>
            <td>${r.meters}</td><td>${r.defects}</td>
            <td><span class="tag ${r.is_trial ? "tag-trial" : "tag-normal"}">${r.is_trial ? "试机" : "生产"}</span></td>
            <td>
              <label class="inline">
                <input type="checkbox" class="trial-toggle" data-row="${r.id}" data-day="${h(d.day)}" ${checked} ${trialPending.has(r.id) ? "disabled" : ""} />
                试机布
              </label>
            </td>
          </tr>`;
        })
        .join("");
      return `<div class="day-block">
        <h3>${h(d.day)} <span class="muted">（明细 ${d.rows.length} 行，试机 ${d.trial_rows} 行，试机米数 ${d.trial_meters}，试机疵点 ${d.trial_defects}）</span></h3>
        <table><thead><tr><th>行号</th><th>机台</th><th>布种</th><th>验布米数</th><th>疵点数</th><th>标记</th><th>操作</th></tr></thead>
        <tbody>${rows}</tbody></table>
      </div>`;
    })
    .join("");
  box.querySelectorAll(".trial-toggle").forEach((el) =>
    el.addEventListener("change", () => toggleTrial(el))
  );
}

async function toggleTrial(el) {
  const rowId = Number(el.dataset.row);
  const day = el.dataset.day;
  const isTrial = el.checked;
  trialPending.add(rowId);
  el.disabled = true;
  try {
    const r = await api(`/api/details/${rowId}/trial`, {
      method: "POST",
      body: JSON.stringify({ is_trial: isTrial, day }),
    });
    show(
      $("#detail-result"),
      true,
      `已保存：#${r.id}（${r.day} ${r.machine}/${r.fabric}）${r.is_trial ? "标为试机布" : "取消试机标记"}`
    );
  } catch (err) {
    el.checked = !isTrial; // 失败回滚勾选状态
    const extra = err.status === 409 ? `\n${detailText(err.details)}` : "";
    show($("#detail-result"), false, `标记未保存：${err.message}${extra}`);
  } finally {
    trialPending.delete(rowId);
    await refreshDetails();
  }
}

// ------------------------------------------------------------ 3. 报表
async function refreshReports() {
  const rows = await api("/api/reports");
  $("#report-table tbody").innerHTML = rows
    .map((r) => `<tr>
        <td>${r.id}</td><td>${h(r.name)}</td><td>${h(r.start_day)}</td><td>${h(r.end_day)}</td>
        <td>${esc(r.machine)}</td><td>${esc(r.fabric)}</td>
        <td><button class="small" data-id="${r.id}">查报表</button></td>
      </tr>`)
    .join("");
  $("#report-table tbody").querySelectorAll("button").forEach((btn) =>
    btn.addEventListener("click", () => queryReport(btn.dataset.id))
  );
}

function detailText(details) {
  if (!details || Object.keys(details).length === 0) return "";
  return "\n" + JSON.stringify(details, null, 2);
}

$("#report-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  const body = {
    name: f.get("name"),
    start_day: f.get("start_day"),
    end_day: f.get("end_day"),
    machine: f.get("machine") || null,
    fabric: f.get("fabric") || null,
  };
  try {
    const r = await api("/api/reports", { method: "POST", body: JSON.stringify(body) });
    show($("#report-result"), true, `登记成功：#${r.id} ${r.name}（覆盖 ${r.days_covered} 个 UTC 日）`);
    e.target.reset();
    await refreshReports();
  } catch (err) {
    let extra = "";
    if (err.details.blocked_sealed_days) {
      extra = "\n冲突封存日：\n" + err.details.blocked_sealed_days
        .map((b) => `· ${b.day}（仅保留按${b.sealed_dimension === "machine" ? "机台" : "布种"}汇总）：${b.reason}`)
        .join("\n");
    } else {
      extra = detailText(err.details);
    }
    show($("#report-result"), false, `登记被拒绝：${err.message}${extra}`);
  }
});

async function queryReport(id) {
  const basis = $("#report-basis").value;
  try {
    const r = await api(`/api/reports/${id}?basis=${encodeURIComponent(basis)}`);
    show($("#report-result"), true, renderSeries(`报表 #${r.report_id} ${r.report_name}`, r));
  } catch (err) {
    show($("#report-result"), false, `查询失败：${err.message}` + detailText(err.details));
  }
}

// ------------------------------------------------------------ 4. 封存
async function refreshSeals() {
  const rows = await api("/api/seals");
  $("#seal-table tbody").innerHTML = rows
    .map((s) => {
      const dim = s.dimension === "machine" ? "按机台" : "按布种";
      const orig = s.groups
        .map((g) => `${h(g.key_name)}: 米=${g.meters}, 疵点=${g.defects}`)
        .join("；");
      const prod = s.legacy_no_production
        ? '<span class="muted">旧封存日，无生产口径</span>'
        : s.groups
            .map((g) => `${h(g.key_name)}: 米=${g.prod_meters}, 疵点=${g.prod_defects}`)
            .join("；");
      return `<tr><td>${s.day}</td>
        <td><span class="tag tag-${s.dimension}">${dim}</span></td>
        <td>${h(s.sealed_at)}</td><td>${h(orig)}</td><td>${prod}</td></tr>`;
    })
    .join("");
}

$("#seal-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  const body = { day: f.get("day"), dimension: f.get("dimension") };
  try {
    const r = await api("/api/seals", { method: "POST", body: JSON.stringify(body) });
    const line = (g) => {
      const key = g[r.dimension];
      return `· ${key}: 米数=${g.meters}, 疵点=${g.defects}, 密度=${fmt(g.density)}` +
        ` ｜ 生产口径：米数=${g.prod_meters}, 疵点=${g.prod_defects}, 密度=${fmt(g.prod_density)}`;
    };
    show(
      $("#seal-result"),
      true,
      `封存成功：${r.day} 按${r.dimension === "machine" ? "机台" : "布种"}汇总，` +
        `删除明细 ${r.detail_rows_deleted} 行（其中试机 ${r.trial_rows} 行），` +
        `两种口径已存入同一份日汇总\n` + r.summary_groups.map(line).join("\n")
    );
    e.target.reset();
    await Promise.all([refreshSeals(), refreshImports(), refreshMeta(), refreshDetails()]);
  } catch (err) {
    const d = err.details || {};
    let text = `封存未执行，明细保留：${err.message}`;
    if (d.unserveable_reports) {
      text += `\n所选【${d.requested_dimension === "machine" ? "按机台" : "按布种"}】无法供数的报表：\n` +
        d.unserveable_reports.map((b) => `· #${b.report_id} ${b.report_name}（机台=${b.machine ?? "不限"} 布种=${b.fabric ?? "不限"}）：${b.reason}`).join("\n");
      text += `\n备选【${d.alternative_dimension === "machine" ? "按机台" : "按布种"}】无法供数的报表：\n` +
        (d.alternative_unserveable_reports.length
          ? d.alternative_unserveable_reports.map((b) => `· #${b.report_id} ${b.report_name}：${b.reason}`).join("\n")
          : "（无，备选分组可以整日封存）");
    } else {
      text += detailText(d);
    }
    show($("#seal-result"), false, text);
  }
});

// ------------------------------------------------------------ 5. 临时查询
function basisLabel(b) {
  return b === "production" ? "生产口径（扣除试机布）" : "原口径（含试机布）";
}

function renderSeries(title, r) {
  const head = `${title}\n区间 ${r.start_day} ~ ${r.end_day}，机台=${r.machine ?? "不限"}，布种=${r.fabric ?? "不限"}，口径=${basisLabel(r.basis)}`;
  const totals = r.totals_withheld
    ? `\n合计：涉及没有生产口径的旧封存日，按区间合计不予给出`
    : `\n合计：米数=${r.total_meters}，疵点=${r.total_defects}，密度=${fmt(r.density)}`;
  const table =
    "\n按日：\n" +
    r.per_day
      .map((d) => {
        const src = d.source === "detail" ? "明细" : d.source ? `汇总(${d.source.split(":")[1]})` : "无数据";
        if (d.production_unavailable) {
          return `  ${d.day}  生产口径不可得（旧封存日）  [${src}]`;
        }
        return `  ${d.day}  米=${d.meters}  疵点=${d.defects}  密度=${fmt(d.density)}  [${src}]`;
      })
      .join("\n");
  let warn = "";
  if (r.no_production_sealed_days && r.no_production_sealed_days.length) {
    warn += "\n生产口径无法给出的旧封存日（不计入区间合计）：\n" +
      r.no_production_sealed_days.map((w) => `  · ${w.day}：${w.reason}`).join("\n");
  }
  if (r.unsourceable_sealed_days && r.unsourceable_sealed_days.length) {
    warn += "\n警告：以下封存日无法按所选维度取数，未计入合计：\n" +
      r.unsourceable_sealed_days.map((w) => `  · ${w.day}：${w.reason}`).join("\n");
  }
  return head + totals + table + warn;
}

$("#query-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  const body = {
    start_day: f.get("start_day"),
    end_day: f.get("end_day"),
    machine: f.get("machine") || null,
    fabric: f.get("fabric") || null,
    basis: f.get("basis"),
  };
  try {
    const r = await api("/api/query", { method: "POST", body: JSON.stringify(body) });
    show($("#query-result"), true, renderSeries("临时查询结果", r));
  } catch (err) {
    show($("#query-result"), false, `查询失败：${err.message}` + detailText(err.details));
  }
});

// ------------------------------------------------------------ 初始化
(async function init() {
  await Promise.all([
    refreshMeta(), refreshImports(), refreshDetails(), refreshReports(), refreshSeals(),
  ]).catch((e) => console.error(e));
})();
