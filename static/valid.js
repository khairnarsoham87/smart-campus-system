/* Is a name, a number or a phone number written properly? The same rules as in classes.py: there they decide, here they help while writing.
   data-need="name | number | phone" on a field. A form with data-strict shows every problem under its field and is not sent before all are gone. */
"use strict";
(() => {
  const need = {
    name: v => !v ? "Write your first and last name." : !/^[A-Za-z][A-Za-z.'\- ]*$/.test(v) ? "Only English letters, no numbers or signs." :
      v.split(/\s+/).filter(w => w.replace(/[^A-Za-z]/g, "").length > 1).length < 2 ? "Write first and last name." : /([a-z])\1\1/i.test(v) ? "This is not a real name." : "",
    number: v => !v ? "Write the number, as on the college ID card." : v.length > 20 || !/^[A-Za-z0-9][A-Za-z0-9/.\- ]*$/.test(v) || !/[1-9]/.test(v) ? "This is not a valid number. It has digits, and letters if they are on the college ID card." : "",
    phone: v => !v ? "Write the 10 digits of your mobile number." : v.length !== 10 ? `It needs 10 digits. You wrote ${v.length}.` :
      !/^[6-9]/.test(v) || /(\d)\1{6}/.test(v) || v === "9876543210" || v === "6789012345" ? "This is not a real mobile number. It starts with 6, 7, 8 or 9." : "",
  };
  const problem = field => {
    const value = field.value.trim();
    if (field.disabled || (!value && !field.required)) return "";
    if (need[field.dataset.need]) return need[field.dataset.need](value);
    return value ? "" : field.tagName === "SELECT" ? "Choose from the list." : "Fill in this line.";
  };
  const show = field => {
    const text = problem(field), box = field.closest(".field");
    let note = box.querySelector(".field-error");
    if (text && !note) { note = document.createElement("span"); note.className = "field-error"; note.id = `error-${field.name}`; box.append(note); }
    if (note) note.textContent = text;
    if (text) { field.setAttribute("aria-invalid", "true"); field.setAttribute("aria-describedby", note.id); } else field.removeAttribute("aria-invalid");
    return !text;
  };
  const fields = form => [...form.querySelectorAll(".field input, .field select")];
  const strict = field => field.form?.dataset.strict !== undefined && field.closest(".field");

  document.addEventListener("input", event => {
    const field = event.target;
    if (field.dataset?.need === "phone") {                       // only digits, +91 or 0 in front goes away
      let digits = field.value.replace(/\D/g, "");
      if (digits.length > 10) digits = digits.replace(/^(91|0)/, "");
      if (field.value !== digits.slice(0, 10)) field.value = digits.slice(0, 10);
    }
    if (field.dataset?.need) field.setCustomValidity(field.form?.dataset.strict === undefined ? problem(field) : "");
    if (strict(field) && field.hasAttribute("aria-invalid")) show(field);
  });
  document.addEventListener("change", event => { if (strict(event.target) && (event.target.value || event.target.hasAttribute("aria-invalid"))) show(event.target); });
  document.addEventListener("submit", event => {
    if (event.target.dataset.strict === undefined) return;
    const wrong = fields(event.target).filter(field => !show(field));
    if (!wrong.length) return;
    event.preventDefault();
    event.stopPropagation();
    wrong[0].focus();
    wrong[0].scrollIntoView({ block: "center" });
  }, true);

  /* the branches belong to the course, the posts belong to the group: the lists change with the choice above them (_ui.html) */
  const option = (text, value = text) => { const o = document.createElement("option"); o.textContent = text; o.value = value; return o; };
  const fill = (select, first, list, more = []) => {
    const now = select.value || select.dataset.now;
    const nodes = [option(first, ""), ...list.map(x => option(x))];
    if (more.length) { const part = document.createElement("optgroup"); part.label = "Offices"; part.append(...more.map(x => option(x))); nodes.push(part); }
    if (now && now === select.dataset.now && !list.includes(now) && !more.includes(now)) nodes.push(option(now));      // saved with this person, but not in Settings any more
    select.replaceChildren(...nodes);
    select.value = [...select.options].some(o => o.value === now) ? now : "";
  };
  document.querySelectorAll("select[data-branches]").forEach(branch => {
    const form = branch.form, all = JSON.parse(branch.dataset.branches), { course, year } = form.elements, every = [...new Set(Object.values(all.courses).flat())];
    const set = () => {
      const kind = form.dataset.kinds ? new FormData(form).get(form.dataset.kinds) : "", staff = kind && kind !== "student", chosen = course?.value;
      if (staff) fill(branch, branch.dataset.first, every, all.offices);
      else if (chosen) fill(branch, branch.dataset.first, all.courses[chosen] || []);
      else fill(branch, form.dataset.kinds ? "Choose the course first" : branch.dataset.first, form.dataset.kinds ? [] : every);
      if (!year) return;
      const most = all.shorter[branch.value] || all.years[chosen] || 4;
      [...year.options].forEach(o => { o.hidden = o.disabled = Number(o.value) > most; });
      if (Number(year.value) > most) year.value = "";
    };
    set();
    form.addEventListener("change", event => { if ([course, branch].includes(event.target) || event.target.name === form.dataset.kinds) { branch.dataset.now = ""; set(); } });
    form.addEventListener("reset", () => setTimeout(set));
  });
  document.querySelectorAll("select[data-posts]").forEach(post => {
    const form = post.form, all = JSON.parse(post.dataset.posts);
    const set = () => { const list = all[new FormData(form).get(form.dataset.kinds)]; if (list) fill(post, "Choose", [...list, "Other"]); };
    set();
    form.addEventListener("change", event => { if (event.target.name === form.dataset.kinds) set(); });
    form.addEventListener("reset", () => setTimeout(set));
  });
  document.querySelectorAll("form[data-strict]").forEach(form => { form.noValidate = true; });
})();
