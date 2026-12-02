// Vista helper: service worker, stato dei promemoria, schermata "Ricevi i promemoria", offline.
(() => {
  const app = document.getElementById("app");
  if (!app) return;
  const base = app.dataset.base;
  const badge = document.getElementById("notif-badge");
  const onb = document.getElementById("onboarding");
  const main = document.getElementById("main");
  const enableBtn = document.getElementById("onb-enable");
  const laterBtn = document.getElementById("onb-later");
  const msg = document.getElementById("onb-msg");
  const offline = document.getElementById("offline");
  const LATER_KEY = "agenda.promemoria.nonAdesso";
  const loadedAt = Date.now();
  let subscribed = false;

  const store = {
    get(k) { try { return localStorage.getItem(k); } catch { return null; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch { /* storage non disponibile */ } },
  };

  // --- installazione come app ----------------------------------------------
  // Chrome (e Samsung Internet recenti) avvisano quando l'app si può installare: teniamo
  // l'evento per aprire la finestra di installazione dal nostro pulsante.
  const INSTALL_LATER_KEY = "agenda.installa.nonAdesso";
  const installCard = document.getElementById("install-card");
  const installBtn = document.getElementById("install-btn");
  const installHelp = document.getElementById("install-help");
  const installSteps = document.getElementById("install-steps");
  let installPrompt = null;
  const standalone = window.matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;

  function installHowTo() {
    const ua = navigator.userAgent;
    if (!window.isSecureContext) {
      return ["Questo link non è sicuro (manca https): chiedi a mamma o papà il link giusto."];
    }
    if (/; wv\)|WhatsApp|FBAN|FBAV|Instagram/.test(ua)) {
      // Browser interno di WhatsApp e simili: da lì non si installa
      return ["Questa pagina è aperta dentro un'altra app (per esempio WhatsApp).",
              "Tocca ⋮ (tre puntini) in alto a destra e scegli “Apri in Chrome” o “Apri nel browser”.",
              "Nella pagina che si apre, tocca di nuovo “Installa l’app”."];
    }
    if (/iPhone|iPad|iPod/.test(ua)) {
      return ["Apri questo link con Safari.", "Tocca il pulsante Condividi (il quadrato con la freccia in su).",
              "Scegli “Aggiungi alla schermata Home”, poi “Aggiungi”."];
    }
    if (/SamsungBrowser/.test(ua)) {
      return ["Tocca il pulsante ☰ (tre righe) in basso a destra.", "Tocca “Aggiungi pagina a”.",
              "Scegli “Schermata Home” e conferma con “Aggiungi”."];
    }
    if (/Firefox/.test(ua)) {
      return ["Tocca il pulsante ⋮ (tre puntini).", "Tocca “Installa” oppure “Aggiungi alla schermata Home”."];
    }
    return ["Tocca il pulsante ⋮ (tre puntini) in alto a destra.",
            "Tocca “Aggiungi a schermata Home” oppure “Installa app”.", "Conferma con “Installa”."];
  }

  function showInstallHelp() {
    installSteps.replaceChildren(...installHowTo().map((text) => {
      const li = document.createElement("li");
      li.textContent = text;
      return li;
    }));
    installHelp.hidden = false;
  }

  function hideInstall() {
    installCard.hidden = true;
    refreshBanner();
  }

  window.addEventListener("beforeinstallprompt", (e) => {
    e.preventDefault();
    installPrompt = e;
  });
  window.addEventListener("appinstalled", () => {
    installPrompt = null;
    hideInstall();
  });

  installBtn.addEventListener("click", async () => {
    if (!installPrompt) {
      showInstallHelp();
      return;
    }
    installPrompt.prompt();
    const { outcome } = await installPrompt.userChoice.catch(() => ({ outcome: "dismissed" }));
    installPrompt = null;
    if (outcome === "accepted") hideInstall(); else showInstallHelp();
  });
  document.getElementById("install-later").addEventListener("click", () => {
    store.set(INSTALL_LATER_KEY, new Date().toISOString());
    hideInstall();
  });
  installCard.hidden = standalone || !!store.get(INSTALL_LATER_KEY);

  const pushSupported = "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
  const swReady = "serviceWorker" in navigator
    ? navigator.serviceWorker.register("/sw.js").then(() => navigator.serviceWorker.ready).catch(() => null)
    : Promise.resolve(null);

  // --- offline -------------------------------------------------------------
  async function checkOnline() {
    let ok = navigator.onLine;
    if (ok) {
      try { ok = (await fetch("/healthz", { cache: "no-store" })).ok; } catch { ok = false; }
    }
    offline.hidden = ok;
    return ok;
  }
  window.addEventListener("online", checkOnline);
  window.addEventListener("offline", checkOnline);
  checkOnline();

  // Aggiorna la pagina (orari relativi, cambiamenti) quando è visibile
  function maybeReload(minAgeMs) {
    if (document.visibilityState !== "visible" || !onb.hidden) return;
    if (Date.now() - loadedAt < minAgeMs) return;
    checkOnline().then((ok) => { if (ok) location.reload(); });
  }
  setInterval(() => maybeReload(5 * 60 * 1000), 60 * 1000);
  document.addEventListener("visibilitychange", () => maybeReload(2 * 60 * 1000));

  // --- promemoria ----------------------------------------------------------
  async function currentSubscription() {
    if (!pushSupported) return null;
    const reg = await swReady;
    return reg ? reg.pushManager.getSubscription() : null;
  }

  async function refreshBadge() {
    const sub = await currentSubscription().catch(() => null);
    subscribed = !!sub && Notification.permission === "granted";
    badge.classList.toggle("on", subscribed);
    badge.classList.toggle("off", !subscribed);
    enableBtn.textContent = subscribed ? "Disattiva promemoria" : "Attiva promemoria";
    return subscribed;
  }

  function showMessage(text) {
    msg.textContent = text;
    msg.hidden = !text;
  }

  function openOnboarding() {
    showMessage("");
    onb.hidden = false;
    main.inert = true;
    onb.scrollTop = 0;
    enableBtn.focus();
  }

  function closeOnboarding() {
    onb.hidden = true;
    main.inert = false;
  }

  function keyToBytes(base64) {
    const pad = "=".repeat((4 - (base64.length % 4)) % 4);
    const raw = atob((base64 + pad).replace(/-/g, "+").replace(/_/g, "/"));
    return Uint8Array.from(raw, (c) => c.charCodeAt(0));
  }

  async function enable() {
    if (!pushSupported) {
      showMessage("Questo browser non riceve notifiche. Apri il link con Chrome e installa l'app.");
      return;
    }
    if (app.dataset.vapid !== "yes") {
      showMessage("I promemoria non sono ancora configurati. Avvisa mamma o papà.");
      return;
    }
    const permission = await Notification.requestPermission();
    if (permission !== "granted") {
      showMessage("Le notifiche sono bloccate. Riattivale dalle impostazioni del sito in Chrome.");
      return;
    }
    const { key } = await (await fetch("/push/vapid-public-key")).json();
    const reg = await swReady;
    const sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: keyToBytes(key) });
    const res = await fetch(`${base}/push/subscribe`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(sub.toJSON()),
    });
    if (!res.ok) throw new Error(`subscribe ${res.status}`);
  }

  async function disable() {
    const sub = await currentSubscription();
    if (!sub) return;
    await fetch(`${base}/push/subscribe`, {
      method: "DELETE",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ endpoint: sub.endpoint }),
    });
    await sub.unsubscribe();
  }

  enableBtn.addEventListener("click", async () => {
    enableBtn.disabled = true;
    try {
      if (subscribed) await disable(); else await enable();
      if (await refreshBadge()) banner.hidden = true;
      if (msg.hidden) closeOnboarding();
    } catch (err) {
      console.error(err);
      showMessage("Non è stato possibile completare. Controlla la connessione e riprova.");
    } finally {
      enableBtn.disabled = false;
    }
  });

  laterBtn.addEventListener("click", closeOnboarding);

  // Striscia in cima alla pagina: il programma resta sempre visibile
  const banner = document.getElementById("push-banner");
  document.getElementById("banner-enable").addEventListener("click", openOnboarding);
  document.getElementById("banner-later").addEventListener("click", () => {
    store.set(LATER_KEY, new Date().toISOString());
    banner.hidden = true;
  });
  badge.addEventListener("click", openOnboarding);
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !onb.hidden) closeOnboarding(); });

  // Invito ad attivare i promemoria solo dove possono funzionare (HTTPS, browser con notifiche),
  // e dopo l'invito a installare l'app: una cosa per volta
  function refreshBanner() {
    const dismissed = !!store.get(LATER_KEY);
    refreshBadge().then((on) => {
      banner.hidden = on || dismissed || !installCard.hidden || !pushSupported || !window.isSecureContext
        || app.dataset.vapid !== "yes";
    });
  }
  refreshBanner();
})();
