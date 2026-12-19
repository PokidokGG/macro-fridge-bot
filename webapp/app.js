const tg = window.Telegram?.WebApp;
if (tg) {
  tg.ready();
  tg.expand();
}

const state = {
  activeTab: "home",
  fridgeItems: [],
  fridgeCategories: {},
  selectedCategory: "all",
  activeStore: "biedronka",
  stores: [],
  recipes: [],
  pendingPreview: null,
};

function haptic(type = "light") {
  try { tg?.HapticFeedback?.impactOccurred(type); } catch {}
}

function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function showToast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.add("show");
  clearTimeout(window._toastTimer);
  window._toastTimer = setTimeout(() => el.classList.remove("show"), 2600);
}

function authHeaders(isJson = false) {
  const headers = {};
  if (tg?.initData) {
    headers["X-Telegram-Init-Data"] = tg.initData;
  }
  if (isJson) {
    headers["Content-Type"] = "application/json";
  }
  return headers;
}

async function apiFetch(url, options = {}) {
  const isForm = options.body instanceof FormData;
  const res = await fetch(url, {
    ...options,
    headers: {
      ...authHeaders(!isForm && !!options.body),
      ...(options.headers || {}),
    },
  });
  let data = null;
  try { data = await res.json(); } catch {}
  if (!res.ok) {
    throw new Error(data?.detail || `Ошибка ${res.status}`);
  }
  return data;
}

function renderAvatar(elId, user) {
  const el = document.getElementById(elId);
  if (!el) return;
  if (user?.photo_url) {
    el.innerHTML = `<img src="${escapeHtml(user.photo_url)}" alt="" />`;
  } else {
    el.textContent = (user?.first_name || "M").slice(0, 1).toUpperCase();
  }
}

function switchTab(tabName) {
  haptic();
  state.activeTab = tabName;
  document.querySelectorAll(".tab-view").forEach((s) => {
    s.classList.toggle("active", s.id === `tab-${tabName}`);
  });
  document.querySelectorAll(".nav-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === tabName);
  });

  if (tabName === "home") loadDashboard();
  if (tabName === "fridge") loadFridge();
  if (tabName === "promos") loadPromos(state.activeStore, false);
  if (tabName === "profile") loadStats();
}

function updateProgressUI(p) {
  const protPct = Math.min(100, Math.round((p.protein / Math.max(1, p.protein_goal)) * 100));
  const kcalPct = Math.min(100, Math.round((p.kcal / Math.max(1, p.kcal_goal)) * 100));
  const circ = 314.16;

  document.getElementById("hero-protein").textContent = Math.round(p.protein);
  document.getElementById("hero-protein-goal").textContent = `/ ${Math.round(p.protein_goal)} г`;
  document.getElementById("hero-kcal").textContent = Math.round(p.kcal);
  document.getElementById("hero-kcal-goal").textContent = `/ ${Math.round(p.kcal_goal)} ккал`;
  document.getElementById("hero-fat").textContent = Math.round(p.fat);
  document.getElementById("hero-carbs").textContent = Math.round(p.carbs);

  document.getElementById("protein-ring").style.strokeDashoffset = circ * (1 - protPct / 100);
  document.getElementById("kcal-bar").style.width = `${kcalPct}%`;
}

async function loadDashboard() {
  try {
    const data = await apiFetch("/api/dashboard");
    renderAvatar("user-avatar", data.user);
    renderAvatar("profile-avatar", data.user);
    document.getElementById("profile-name").textContent = data.user.first_name;
    document.getElementById("header-sub").textContent = `Привет, ${data.user.first_name}`;

    updateProgressUI(data.progress);
    document.getElementById("strip-fridge-count").textContent = data.fridge_count;
    document.getElementById("strip-low-count").textContent = data.low_stock_count;
    document.getElementById("strip-weekly-spent").textContent = `${data.weekly_spent.toFixed(0)} zł`;

    const mealsEl = document.getElementById("today-meals-list");
    if (!data.meals.length) {
      mealsEl.innerHTML = `<div class="empty-state">Сегодня пока пусто. Сфоткай тарелку или запиши еду текстом.</div>`;
      return;
    }

    mealsEl.innerHTML = data.meals
      .map(
        (m) => `
        <div class="item-card">
          <div class="item-info">
            <div class="item-title">${escapeHtml(m.meal_name || "Приём пищи")}</div>
            <div class="item-sub">${escapeHtml(m.time_str || "")} • <b>+${Number(m.protein).toFixed(1)}г Б</b> • ${Math.round(m.kcal)} ккал</div>
          </div>
          <button class="icon-del" data-del-meal="${m.id}" title="Удалить">×</button>
        </div>`
      )
      .join("");
  } catch (e) {
    showToast(e.message);
  }
}

async function loadFridge() {
  const listEl = document.getElementById("fridge-list");
  try {
    const data = await apiFetch("/api/fridge");
    state.fridgeItems = data.items;
    state.fridgeCategories = data.categories;
    renderFridgeFilters();
    renderFridgeList();
  } catch (e) {
    listEl.innerHTML = `<div class="empty-state">${escapeHtml(e.message)}</div>`;
  }
}

function renderFridgeFilters() {
  const wrap = document.getElementById("fridge-filters");
  const presentCats = new Set(state.fridgeItems.map((i) => i.category));
  const chips = [{ key: "all", label: "Все" }];
  for (const [key, meta] of Object.entries(state.fridgeCategories)) {
    if (presentCats.has(key)) {
      chips.push({ key, label: `${meta.emoji} ${meta.label}` });
    }
  }
  wrap.innerHTML = chips
    .map(
      (c) => `<button class="filter-chip ${state.selectedCategory === c.key ? "active" : ""}" data-cat="${escapeHtml(c.key)}">${escapeHtml(c.label)}</button>`
    )
    .join("");
}

function renderFridgeList() {
  const listEl = document.getElementById("fridge-list");
  const items =
    state.selectedCategory === "all"
      ? state.fridgeItems
      : state.fridgeItems.filter((i) => i.category === state.selectedCategory);

  if (!items.length) {
    listEl.innerHTML = `<div class="empty-state">Здесь пока пусто. Загрузи фото холодильника или чека!</div>`;
    return;
  }

  listEl.innerHTML = items
    .map((item) => {
      const meta = state.fridgeCategories[item.category] || { emoji: "📦" };
      const step = item.unit === "pcs" ? 1 : 50;
      const prot = Number(item.protein_100g || 0);
      return `
        <div class="item-card">
          <div class="item-info">
            <div class="item-title">${meta.emoji} ${escapeHtml(item.canonical_name)}</div>
            <div class="item-sub">Б: ${prot.toFixed(1)}г • ${Math.round(item.kcal_100g)} ккал</div>
          </div>
          <div class="stepper">
            <button class="step-btn" data-step="-${step}" data-id="${item.id}">−</button>
            <span class="step-qty">${Math.round(item.quantity)} ${escapeHtml(item.unit)}</span>
            <button class="step-btn" data-step="${step}" data-id="${item.id}">+</button>
            <button class="icon-del" data-del-item="${item.id}" title="Удалить">×</button>
          </div>
        </div>`;
    })
    .join("");
}

async function generateRecipesUI() {
  const btn = document.getElementById("btn-gen-recipes");
  const listEl = document.getElementById("recipes-list");
  const wish = document.getElementById("recipe-wish").value.trim();

  btn.disabled = true;
  btn.textContent = "Подбираю...";
  listEl.innerHTML = `<div class="empty-state">Шеф смотрит твои остатки и считает белок...</div>`;

  try {
    const data = await apiFetch("/api/recipes", {
      method: "POST",
      body: JSON.stringify({ wish }),
    });
    state.recipes = data.recipes || [];

    if (!state.recipes.length) {
      listEl.innerHTML = `<div class="empty-state">Не удалось подобрать рецепт из текущих продуктов.</div>`;
      return;
    }

    listEl.innerHTML = state.recipes
      .map((rec, idx) => {
        const ings = rec.ingredients
          .map((i) => `<span class="chip">${escapeHtml(i.canonical_name)} (${Math.round(i.quantity)} ${escapeHtml(i.unit)})</span>`)
          .join("");
        return `
          <div class="recipe-card">
            <div class="item-title" style="font-size:16px">${escapeHtml(rec.title)}</div>
            <div class="recipe-meta">
              <span class="badge missing">~${rec.cook_time_min} мин</span>
              <span class="badge deal">${Math.round(rec.totals.protein)}г белка</span>
              <span class="chip">${Math.round(rec.totals.kcal)} ккал</span>
            </div>
            <div class="chips-row" style="padding-bottom:4px;flex-wrap:wrap">${ings}</div>
            <p class="recipe-instr">${escapeHtml(rec.instructions)}</p>
            <button class="primary-btn full" data-cook-idx="${idx}">Приготовил и съел</button>
          </div>`;
      })
      .join("");
  } catch (e) {
    listEl.innerHTML = `<div class="empty-state">${escapeHtml(e.message)}</div>`;
  } finally {
    btn.disabled = false;
    btn.textContent = "Подобрать 2 рецепта";
  }
}

async function loadPromos(storeKey = "biedronka", refresh = false) {
  state.activeStore = storeKey;
  const listEl = document.getElementById("promos-list");
  const metaEl = document.getElementById("promo-meta");

  if (refresh || !listEl.children.length) {
    listEl.innerHTML = `<div class="empty-state">Проверяю свежую газетку на Blix...</div>`;
  }

  try {
    const data = await apiFetch(`/api/promos?store=${encodeURIComponent(storeKey)}&refresh=${refresh}`);
    state.stores = data.stores || [];

    document.getElementById("store-tabs").innerHTML = state.stores
      .map(
        (s) => `<button class="seg-btn ${s.key === data.active_store ? "active" : ""}" data-store="${escapeHtml(s.key)}">${escapeHtml(s.emoji)} ${escapeHtml(s.name)}</button>`
      )
      .join("");

    metaEl.textContent = data.leaflet_id
      ? `Источник: blix.pl • газетка #${data.leaflet_id}${data.from_cache ? " (из кэша)" : ""}`
      : "";

    if (!data.promos.length) {
      listEl.innerHTML = `<div class="empty-state">Пока не удалось разобрать свежую газетку ${escapeHtml(data.store_name)}.</div>`;
      return;
    }

    listEl.innerHTML = data.promos
      .map((p) => {
        const badgeHtml =
          p.fridge_badge === "low"
            ? `<span class="badge low">Заканчивается</span>`
            : p.fridge_badge === "missing"
            ? `<span class="badge missing">Нет дома</span>`
            : "";
        const dealBadge = p.discount_pct
          ? `<span class="badge deal">-${p.discount_pct}%</span>`
          : `<span class="badge deal">${escapeHtml(p.promo_type || "Акция")}</span>`;

        const priceBlock =
          p.promo_price != null
            ? `<span class="price-new">${Number(p.promo_price).toFixed(2)} zł</span>`
            : "";
        const oldPrice =
          p.regular_price != null && p.promo_price != null && Number(p.regular_price) > Number(p.promo_price)
            ? `<span class="price-old">${Number(p.regular_price).toFixed(2)} zł</span>`
            : "";
        const unit = p.price_unit ? `<span class="price-unit">${escapeHtml(p.price_unit)}</span>` : "";

        const foot = [];
        if (p.promo_condition) foot.push(escapeHtml(p.promo_condition));
        if (p.valid_until) foot.push(escapeHtml(p.valid_until));
        if (Number(p.protein_100g) >= 5) foot.push(`Б: ~${Math.round(p.protein_100g)}г/100г`);

        return `
          <div class="promo-card">
            <div class="promo-top">
              <div class="promo-name">${escapeHtml(p.product_name)}</div>
              <div style="display:flex;gap:4px">${badgeHtml}${dealBadge}</div>
            </div>
            <div class="promo-price-row">${priceBlock}${oldPrice}${unit}</div>
            <div class="promo-foot">${foot.map((f) => `<span class="chip">${f}</span>`).join("")}</div>
          </div>`;
      })
      .join("");

    if (refresh) showToast("Скидки обновлены");
  } catch (e) {
    listEl.innerHTML = `<div class="empty-state">${escapeHtml(e.message)}</div>`;
  }
}

async function loadStats() {
  try {
    const data = await apiFetch("/api/stats");
    document.getElementById("stats-total").textContent = `${data.total.toFixed(2)} zł`;
    document.getElementById("goal-protein").value = Math.round(data.goals.protein_goal);
    document.getElementById("goal-kcal").value = Math.round(data.goals.kcal_goal);

    const barsEl = document.getElementById("stats-bars");
    if (!data.categories.length) {
      barsEl.innerHTML = `<div class="muted">За последние 7 дней чеков ещё не было.</div>`;
      return;
    }

    barsEl.innerHTML = data.categories
      .map(
        (c) => `
        <div class="stat-bar-row">
          <div class="stat-bar-top">
            <span>${escapeHtml(c.emoji)} ${escapeHtml(c.label)}</span>
            <b>${c.spent.toFixed(2)} zł (${c.pct}%)</b>
          </div>
          <div class="mini-bar" style="margin:2px 0 0"><div class="mini-bar-fill" style="width:${c.pct}%;background:var(--accent)"></div></div>
        </div>`
      )
      .join("");
  } catch (e) {
    showToast(e.message);
  }
}

function openSheet(id) {
  document.getElementById(id).classList.add("open");
}

function closeSheet(id) {
  document.getElementById(id).classList.remove("open");
}

function openPreview(data) {
  state.pendingPreview = data;
  const titleEl = document.getElementById("preview-title");
  const subEl = document.getElementById("preview-subtitle");
  const itemsEl = document.getElementById("preview-items");
  const sumEl = document.getElementById("preview-summary");
  const btnEl = document.getElementById("btn-confirm-preview");

  if (data.image_type === "meal") {
    titleEl.textContent = data.meal_name || "Приготовленное блюдо";
    subEl.textContent = "Спишу использованные продукты и запишу белок";
    btnEl.textContent = "Съел и списать";
    sumEl.textContent = `Итого: +${data.total_macros.protein}г белка • ${Math.round(data.total_macros.kcal)} ккал`;
  } else if (data.image_type === "receipt") {
    titleEl.textContent = `Чек: ${data.store_name || "Магазин"}`;
    subEl.textContent = "Обновлю холодильник и запишу расходы";
    btnEl.textContent = "Сохранить чек";
    sumEl.textContent = data.total_amount
      ? `Сумма чека: ${Number(data.total_amount).toFixed(2)} zł`
      : `Позиций: ${data.items.filter((i) => i.is_food !== false).length}`;
  } else {
    titleEl.textContent = "Найдено на фото";
    subEl.textContent = "Добавлю продукты в виртуальный холодильник";
    btnEl.textContent = "Добавить всё";
    sumEl.textContent = `Позиций: ${data.items.length}`;
  }

  itemsEl.innerHTML = data.items
    .filter((i) => data.image_type === "receipt" ? i.is_food !== false : true)
    .map((item) => {
      let detail = "";
      const unit = item.unit || "";
      if (data.image_type === "meal") {
        if (item.in_fridge && !item.unit_mismatch) {
          detail = `-${Math.round(item.quantity)} ${unit} (останется ${Math.round(item.projected_qty)})`;
        } else if (item.unit_mismatch) {
          detail = `~${Math.round(item.quantity)} ${unit} (другие ед. изм., учту КБЖВ)`;
        } else {
          detail = `~${Math.round(item.quantity)} ${unit} (учту только КБЖВ)`;
        }
      } else {
        const priceStr = item.price ? ` • ${Number(item.price).toFixed(2)} zł` : "";
        if (item.in_fridge && !item.unit_mismatch) {
          detail = `+${Math.round(item.quantity)} ${unit} (станет ${Math.round(item.projected_qty)})${priceStr}`;
        } else if (item.unit_mismatch) {
          detail = `+${Math.round(item.quantity)} ${unit} (другие ед. изм., сохраню отдельно)${priceStr}`;
        } else {
          detail = `${Math.round(item.quantity)} ${unit} • Б: ${Number(item.protein_100g).toFixed(1)}г${priceStr}`;
        }
      }
      return `
        <div class="item-card">
          <div class="item-info">
            <div class="item-title">${escapeHtml(item.canonical_name)}</div>
            <div class="item-sub">${escapeHtml(detail)}</div>
          </div>
        </div>`;
    })
    .join("");

  openSheet("preview-sheet");
}

// --- События ---
document.querySelectorAll(".nav-btn").forEach((btn) => {
  btn.addEventListener("click", () => switchTab(btn.dataset.tab));
});

document.querySelectorAll("[data-jump]").forEach((btn) => {
  btn.addEventListener("click", () => switchTab(btn.dataset.jump));
});

document.querySelectorAll("[data-close]").forEach((btn) => {
  btn.addEventListener("click", () => closeSheet(btn.dataset.close));
});

const photoInput = document.getElementById("photo-input");
document.getElementById("btn-scan-photo").addEventListener("click", () => photoInput.click());
document.getElementById("btn-fridge-scan").addEventListener("click", () => photoInput.click());

photoInput.addEventListener("change", async () => {
  const file = photoInput.files?.[0];
  photoInput.value = "";
  if (!file) return;

  showToast("Анализирую фото...");
  const fd = new FormData();
  fd.append("file", file);

  try {
    const preview = await apiFetch("/api/scan", { method: "POST", body: fd });
    openPreview(preview);
  } catch (e) {
    showToast(e.message);
  }
});

document.getElementById("btn-log-text").addEventListener("click", () => openSheet("text-sheet"));
document.getElementById("btn-parse-text").addEventListener("click", async () => {
  const text = document.getElementById("meal-text-input").value.trim();
  if (!text) return;

  const btn = document.getElementById("btn-parse-text");
  btn.disabled = true;
  btn.textContent = "Считаю...";
  try {
    const preview = await apiFetch("/api/meal/text", {
      method: "POST",
      body: JSON.stringify({ text }),
    });
    document.getElementById("meal-text-input").value = "";
    closeSheet("text-sheet");
    openPreview(preview);
  } catch (e) {
    showToast(e.message);
  } finally {
    btn.disabled = false;
    btn.textContent = "Рассчитать";
  }
});

document.getElementById("btn-confirm-preview").addEventListener("click", async () => {
  if (!state.pendingPreview) return;
  const btn = document.getElementById("btn-confirm-preview");
  btn.disabled = true;
  try {
    const res = await apiFetch("/api/scan/confirm", {
      method: "POST",
      body: JSON.stringify(state.pendingPreview),
    });
    closeSheet("preview-sheet");
    state.pendingPreview = null;
    haptic("medium");
    if (res.status === "meal_logged") {
      showToast(`+${res.macros.protein}г белка записано!`);
    } else if (res.status === "receipt_saved") {
      showToast(`Чек сохранён (${res.added_count} поз.)`);
    } else {
      showToast(`Добавлено позиций: ${res.added_count}`);
    }
    loadDashboard();
    if (state.activeTab === "fridge") loadFridge();
  } catch (e) {
    showToast(e.message);
  } finally {
    btn.disabled = false;
  }
});

document.getElementById("today-meals-list").addEventListener("click", async (e) => {
  const delBtn = e.target.closest("[data-del-meal]");
  if (!delBtn) return;
  try {
    await apiFetch(`/api/meals/${delBtn.dataset.delMeal}`, { method: "DELETE" });
    showToast("Запись удалена");
    loadDashboard();
  } catch (err) {
    showToast(err.message);
  }
});

document.getElementById("fridge-filters").addEventListener("click", (e) => {
  const chip = e.target.closest("[data-cat]");
  if (!chip) return;
  state.selectedCategory = chip.dataset.cat;
  renderFridgeFilters();
  renderFridgeList();
});

document.getElementById("fridge-list").addEventListener("click", async (e) => {
  const stepBtn = e.target.closest("[data-step]");
  const delBtn = e.target.closest("[data-del-item]");

  if (stepBtn) {
    const id = Number(stepBtn.dataset.id);
    const delta = Number(stepBtn.dataset.step);
    const item = state.fridgeItems.find((i) => i.id === id);
    if (!item) return;

    const newQty = Math.max(0, +(Number(item.quantity) + delta).toFixed(1));
    haptic();
    try {
      const res = await apiFetch(`/api/fridge/${id}`, {
        method: "PATCH",
        body: JSON.stringify({ quantity: newQty }),
      });
      if (res.deleted) {
        state.fridgeItems = state.fridgeItems.filter((i) => i.id !== id);
        showToast("Продукт убран из запасов");
      } else {
        item.quantity = res.quantity;
      }
      renderFridgeList();
    } catch (err) {
      showToast(err.message);
    }
  } else if (delBtn) {
    const id = Number(delBtn.dataset.delItem);
    try {
      await apiFetch(`/api/fridge/${id}`, { method: "DELETE" });
      state.fridgeItems = state.fridgeItems.filter((i) => i.id !== id);
      renderFridgeFilters();
      renderFridgeList();
      showToast("Удалено");
    } catch (err) {
      showToast(err.message);
    }
  }
});

document.getElementById("btn-gen-recipes").addEventListener("click", generateRecipesUI);

document.getElementById("recipes-list").addEventListener("click", async (e) => {
  const cookBtn = e.target.closest("[data-cook-idx]");
  if (!cookBtn) return;
  const rec = state.recipes[Number(cookBtn.dataset.cookIdx)];
  if (!rec) return;

  cookBtn.disabled = true;
  try {
    const res = await apiFetch("/api/recipes/cook", {
      method: "POST",
      body: JSON.stringify({ title: rec.title, ingredients: rec.ingredients }),
    });
    haptic("medium");
    showToast(`Списано! +${res.macros.protein}г белка`);
    cookBtn.textContent = "Готово ✓";
    loadDashboard();
  } catch (err) {
    cookBtn.disabled = false;
    showToast(err.message);
  }
});

document.getElementById("store-tabs").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-store]");
  if (!btn) return;
  haptic();
  loadPromos(btn.dataset.store, false);
});

document.getElementById("btn-refresh-promos").addEventListener("click", () => {
  haptic();
  loadPromos(state.activeStore, true);
});

document.getElementById("btn-save-goals").addEventListener("click", async () => {
  const protein_goal = Number(document.getElementById("goal-protein").value);
  const kcal_goal = Number(document.getElementById("goal-kcal").value);
  try {
    await apiFetch("/api/goals", {
      method: "PUT",
      body: JSON.stringify({ protein_goal, kcal_goal }),
    });
    haptic("medium");
    showToast("Цель сохранена");
    loadDashboard();
  } catch (err) {
    showToast(err.message);
  }
});

// Старт
loadDashboard();