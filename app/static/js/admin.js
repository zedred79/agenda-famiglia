// Pannello admin: cassetto laterale, testo dell'avviso in Modifica compito, copia link.
(() => {
  const drawer = document.getElementById("drawer");

  function closeDrawer() {
    if (!drawer || !drawer.firstElementChild) return false;
    drawer.replaceChildren();
    document.body.classList.remove("drawer-open");
    return true;
  }

  document.addEventListener("click", (e) => {
    const closer = e.target.closest("[data-close-drawer]");
    if (closer && drawer && drawer.contains(closer) && closeDrawer()) e.preventDefault();

    const copy = e.target.closest("[data-copy]");
    if (copy) {
      e.preventDefault();
      const text = copy.dataset.copy;
      const done = () => {
        const old = copy.textContent;
        copy.textContent = "Copiato!";
        setTimeout(() => { copy.textContent = old; }, 1500);
      };
      if (navigator.clipboard && window.isSecureContext) {
        navigator.clipboard.writeText(text).then(done, () => window.prompt("Copia il link:", text));
      } else {
        window.prompt("Copia il link:", text);
      }
    }
  });

  // Organizza: una tendina scelta non è più "da decidere"
  document.addEventListener("change", (e) => {
    const sel = e.target.closest(".plan-form select");
    if (sel) sel.classList.toggle("empty", sel.value === "none");
  });

  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeDrawer(); });

  function initWhere(root) {
    // Con la mensa non c'è nessuno da scegliere: si nasconde "Chi lo fa?"
    const where = root.querySelector("#where");
    const who = root.querySelector("#who");
    if (!where || !who) return;
    const update = () => {
      const picked = where.querySelector('input[name="where"]:checked');
      who.hidden = !!picked && picked.value === "canteen";
    };
    where.addEventListener("change", update);
    const details = where.querySelector(".other-person");
    if (details) {
      details.addEventListener("toggle", () => {
        if (details.open) details.querySelector('input[value="new"]').checked = true;
        update();
      });
    }
  }

  function initPanel(root) {
    initWhere(root);
    const names = root.querySelector("#notify-names");
    if (!names) return;
    const old = names.dataset.old;
    const update = () => {
      const picked = root.querySelector('input[name="assignee"]:checked');
      let fresh = picked ? picked.dataset.name : "";
      if (picked && picked.value === "new") {
        fresh = (root.querySelector('input[name="new_name"]').value || "").trim() || "la nuova persona";
      }
      const list = [fresh, old].filter((v, i, a) => v && a.indexOf(v) === i);
      names.textContent = list.length ? list.join(" e ") : "chi è coinvolto";
    };
    root.addEventListener("change", update);
    root.addEventListener("input", (e) => { if (e.target.name === "new_name") update(); });
    const details = root.querySelector("#who .other-person");
    if (details) {
      details.addEventListener("toggle", () => {
        if (details.open) details.querySelector('input[value="new"]').checked = true;
        update();
      });
    }
    update();
  }

  document.addEventListener("htmx:after:swap", () => {
    if (drawer && drawer.firstElementChild) {
      document.body.classList.add("drawer-open");
      initPanel(drawer);
      const focusable = drawer.querySelector("h1");
      if (focusable) { focusable.tabIndex = -1; focusable.focus(); }
    }
  });

  initPanel(document);
})();
