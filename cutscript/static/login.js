/* Sign-in page: access code, then (if turned on) the authenticator code. */
const q = new URLSearchParams(location.search);
const err = document.getElementById("err");
const say = m => { err.textContent = m; err.hidden = !m; };
if (q.get("e") === "code") say("That access code isn't valid. Ask the owner for a new invite link.");
if (q.get("e") === "slow") say("Too many tries. Wait 5 minutes and try again.");

if (q.get("step") === "2fa") {
  document.getElementById("stepCode").hidden = true;
  document.getElementById("step2fa").hidden = false;
  const boxes = [...document.querySelectorAll("#otp input")];
  boxes[0].focus();
  const code = () => boxes.map(b => b.value).join("");
  boxes.forEach((b, i) => {
    b.addEventListener("input", () => {
      const d = b.value.replace(/\D/g, "");
      if (d.length > 1) {                                   // pasted or autofilled the whole code
        d.slice(0, 6).split("").forEach((c, k) => boxes[k] && (boxes[k].value = c));
        boxes[Math.min(5, d.length - 1)].focus();
      } else { b.value = d; if (d && boxes[i + 1]) boxes[i + 1].focus(); }
      if (code().length === 6) submit();
    });
    b.addEventListener("keydown", e => { if (e.key === "Backspace" && !b.value && boxes[i - 1]) boxes[i - 1].focus(); });
  });
  let busy = false;
  async function submit(e) {
    e?.preventDefault();
    if (busy || code().length !== 6) return;
    busy = true; say("");
    const r = await fetch("/api/login/2fa", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ code: code() }) });
    busy = false;
    if (r.ok) return location.replace("/");
    const j = await r.json().catch(() => ({}));
    say(j.error || "Couldn't verify.");
    document.getElementById("otp").classList.add("shake");
    setTimeout(() => document.getElementById("otp").classList.remove("shake"), 500);
    boxes.forEach(b => (b.value = "")); boxes[0].focus();
  }
  document.getElementById("otpForm").addEventListener("submit", submit);
}
