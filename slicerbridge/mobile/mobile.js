"use strict";
const el = id => document.getElementById(id);
const show = name => { for (const id of ["login","upload","job"]) el(id).hidden = id !== name; };
const describe = p => p === "fit"
  ? "0.20 mm Standard · X +90° · 4 walls · 30% infill · 5 mm outer brim · Auto supports"
  : "0.16 mm Standard · Original orientation · Studio defaults";
const settings = () => el("settings").textContent = describe(el("profile").value);
el("profile").onchange = settings;
settings();
let machine, token, current, key, timer, generation = 0;
const notice = message => el("notice").textContent = message;
async function api(path, body, extra = {}) {
  const response = await fetch(path, {method: body ? "POST" : "GET", body, cache:"no-store",
    headers: {Authorization: "Bearer " + token, ...extra}});
  const result = await response.json();
  if (!response.ok) throw Error(result.error || "Queue unavailable");
  return result;
}
const run = async fn => { notice(""); try { await fn(); } catch (e) { notice(e.message); } };
async function list() {
  ++generation;
  clearTimeout(timer);
  machine = (await api("/target")).printer;
  el("machine").textContent = machine.toUpperCase();
  const jobs = await api("/jobs");
  show("upload");
  current = null;
  el("exit").hidden = false;
  el("token").value = "";
  el("recent").replaceChildren(...jobs.map(job => {
    const button = document.createElement("button");
    button.className = "secondary";
    button.textContent = job.id.slice(0,8) + " · " + job.state.replaceAll("_"," ");
    button.onclick = () => run(() => openJob(job.id));
    return button;
  }));
}
el("exit").onclick = () => location.reload();
el("enter").onclick = () => { token = el("token").value.trim(); run(list); };
el("back").onclick = () => run(list);
el("file").onchange = el("profile").oninput = () => { key = null; };
el("submit").onclick = () => run(async () => {
  const file = el("file").files[0];
  if (!file || !/\.(stl|3mf)$/i.test(file.name) || !file.size || file.size > 12582912)
    throw Error("Choose an STL or 3MF up to 12 MiB.");
  key ||= crypto.randomUUID();
  const params = new URLSearchParams({format:file.name.split(".").pop().toLowerCase(),
    profile:el("profile").value, printer:machine, material:"PLA"});
  el("submit").disabled = true;
  try {
    const job = await api("/jobs?" + params, file, {"Idempotency-Key":key});
    el("file").value = "";
    key = null;
    await openJob(job.id);
  } finally { el("submit").disabled = false; }
});
function enable() {
  el("approve").disabled = !(el("agree").checked && (el("bedLabel").hidden || el("bed").checked)
    && el("preview").complete && el("preview").naturalWidth);
}
el("preview").onload = el("agree").onchange = el("bed").onchange = enable;
const finished = ["handoff","completed","failed","canceled","unknown","reconciled"];
function render(j) {
  show("job");
  const r = j.review, s = j.state;
  const fresh = current?.binding !== j.binding || current?.id !== j.id;
  current = j;
  el("state").textContent = s.replaceAll("_"," ");
  el("title").textContent = j.spec.printer.toUpperCase() + " · Generic PLA / " + j.spec.target;
  el("identity").textContent = j.id.slice(0,8) + " · " + j.spec.kind.toUpperCase() + " · " + j.spec.source_sha256.slice(0,12);
  el("note").textContent = ({
    queued:"Waiting for the paired worker.", claimed:"Worker connected.", validating:"Checking model geometry.",
    slicing:"Slicing locally in Bambu Studio.", approved:"Waiting for the worker to collect your approval.",
    submitting:"Waiting for the worker. Do not submit again.",
    handoff:(j.events.at(-1).reason === "connect_unavailable" ? "Connect launch unconfirmed. Check the app first. " : "") +
      "No print started by SlicerBridge. Open " + j.id + ".gcode.3mf on the worker. Verify the " + j.spec.printer.toUpperCase() + ", nozzle, PLA and clear bed in Bambu Studio or Connect before printing.",
    unknown:"Submission status is unknown. Check the printer and job history before releasing the queue. Do not retry.",
    failed:"Job stopped. " + (j.events.at(-1).reason || "").replaceAll("_"," "),
    reconciled:"Operator checked the printer. Print outcome unverified. Queue released.",
    canceled:j.events.at(-1).reason === "printer_canceled" ? "Printer confirmed cancellation." : "Job canceled before dispatch."
  })[s] || "";
  el("cancel").hidden = finished.includes(s) || ["printing","submitting"].includes(s);
  el("resolve").hidden = s !== "unknown";
  el("review").hidden = !r;
  el("events").replaceChildren(...j.events.map(event => {
    const li = document.createElement("li");
    li.textContent = new Date(event.at*1000).toLocaleTimeString() + " · " + event.state.replaceAll("_"," ")
      + (event.reason ? " · " + event.reason.replaceAll("_"," ") : "");
    return li;
  }));
  if (!r) return;
  if (fresh) {
    el("agree").checked = el("bed").checked = false;
    el("preview").src = "data:image/png;base64," + r.preview;
  }
  el("estimate").textContent = r.time + " · " + r.grams + " g · " + r.layers + " layers";
  el("dimensions").textContent = r.size.join(" × ") + " mm";
  el("preset").textContent = "0.4 mm · Textured PEI · " + describe(j.spec.profile) + " · Studio " + r.studio;
  el("source").textContent = j.spec.source_sha256;
  el("hash").textContent = r.package_sha256;
  el("approval").hidden = s !== "awaiting_approval";
  el("bedLabel").hidden = r.mode !== "direct";
  el("expires").textContent = "Review by " + new Date(j.deadline*1000).toLocaleTimeString();
  el("approve").textContent = {manual:"Approve file handoff",connect:"Open in Bambu Connect",direct:"Approve and start print"}[r.mode];
  el("warning").textContent = r.mode === "direct" ? "Live printer · Firmware " + r.firmware :
    (r.model_id ? "" : "Studio omitted the machine ID. ") +
    (r.mode === "manual" ? "File handoff only. " : "Vendor confirmation required. ") +
    "Printer readiness is unverified. This approval cannot start a print.";
  enable();
}
async function openJob(id) {
  const seq = ++generation;
  clearTimeout(timer);
  const poll = async () => {
    try {
      const job = await api("/jobs/" + id);
      if (seq !== generation) return;
      notice("");
      render(job);
      if (finished.includes(job.state)) return;
    } catch (e) {
      if (seq !== generation) return;
      notice("Status unavailable. " + e.message);
      el("approval").hidden = true;
    }
    timer = setTimeout(poll, 2000);
  };
  await poll();
}
function act(op, data = {}) {
  const id = current.id;
  ++generation;
  clearTimeout(timer);
  el("approval").hidden = true;
  run(async () => {
    try { await api("/jobs/" + id + "/" + op, JSON.stringify(data)); }
    finally { await openJob(id); }
  });
}
el("approve").onclick = () => act("approve", {reviewed:el("agree").checked, bed_ready:el("bed").checked, binding:current.binding});
el("cancel").onclick = () => act("cancel");
el("resolve").onclick = () => act("reconcile", {printer_checked:true});
