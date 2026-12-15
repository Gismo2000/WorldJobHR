const modelDialog = $("model-dialog");
const provider = $("model-provider");
const modelLabels = { local: "Ollama", codex: "OpenAI", claude: "Claude", cloud: "Cloud" };
const modelHelp = {
  local: "Чат и анализ резюме работают через локальную Qwen. Для смыслового поиска всегда используется локальная BGE-M3. При смене подключения начнётся новый диалог.",
  codex: "Укажите API-ключ OpenAI и ID доступной модели с поддержкой Responses API и инструментов. Можно вставить адрес с /v1/responses.",
  claude: "Используйте ключ Anthropic и ID модели Claude. Можно вставить полный адрес с /v1/messages.",
  cloud: "Подходит для сервисов с поддержкой Chat Completions и инструментов. Укажите базовый адрес или полный путь с /chat/completions."
};

function showActiveModel(data) {
  modelState = data;
  const active = data.profiles[data.active];
  const name = modelLabels[data.active] + " · " + active.model;
  $("active-model").textContent = name;
  $("model-current").textContent = "Сейчас работает " + name;
}

function editProfile() {
  const local = provider.value === "local";
  const config = modelState.profiles[provider.value];
  $("model-help").textContent = modelHelp[provider.value];
  $("model-result").textContent = "";
  $("remote-fields").hidden = local;
  for (const field of $("remote-fields").querySelectorAll("input")) field.disabled = local;
  $("model-url").value = config.url;
  $("model-name").value = config.model;
  $("model-key").value = "";
  $("model-key").required = !local && !config.saved;
  $("model-key").placeholder = config.saved ? "Ключ сохранён · введите новый для замены" : "Введите ключ API";
  $("key-note").textContent = modelState.persistent
    ? "Профили общие для этой установки. Windows шифрует ключи для текущей учётной записи. При смене адреса введите ключ заново."
    : "Профили действуют до остановки сервера.";
  $("model-background").checked = config.background;
  $("model-consent").checked = false;
  $("forget-model").hidden = !config.saved;
  $("save-model").textContent = local ? "Использовать Qwen" : "Проверить и подключить";
}

async function changeModel(remove) {
  if (busy) return modelResult("Дождитесь окончания ответа в чате.", true);
  const name = provider.value;
  if (remove && !confirm("Удалить адрес и ключ " + modelLabels[name] + "? Если профиль активен, включится локальная Qwen.")) return;
  const data = remove ? {provider: name, remove: true} : {
    provider: name, model: $("model-name").value.trim(), url: $("model-url").value.trim(),
    key: $("model-key").value.trim(), background: $("model-background").checked,
    consent: $("model-consent").checked
  };
  $("model-fields").disabled = true;
  $("close-model").disabled = true;
  modelResult(remove ? "Удаляем профиль…" : "Проверяем подключение…");
  try {
    const next = await request("PUT", "/model", data);
    if ((!remove || name === modelState.active) && (name !== "local" || modelState.active !== "local")) {
      newChat();
      resetPlan();
    }
    showActiveModel(next);
    provider.value = next.active;
    editProfile();
    modelResult(remove ? "Профиль удалён." : "Подключение проверено. Настройки применены.");
    statusSearch().catch(e => showError(e.message));
  } catch (e) {
    modelResult(e.message.replace(/^PUT .*? → \d+: /, ""), true);
  } finally {
    $("model-fields").disabled = false;
    $("close-model").disabled = false;
  }
}
function modelResult(text, error = false) {
  $("model-result").textContent = text;
  $("model-result").classList.toggle("failed", error);
}
$("open-model").onclick = async () => {
  try {
    const data = await request("GET", "/model");
    if (modelState && data.revision !== modelState.revision) {
      return showError("Настройки изменились в другом окне. Обновите страницу для нового диалога.");
    }
    showActiveModel(data);
    provider.value = data.active;
    editProfile();
    modelDialog.showModal();
  } catch (e) { showError(e.message); }
};
provider.onchange = editProfile;
$("model-form").onsubmit = e => { e.preventDefault(); changeModel(false); };
$("forget-model").onclick = () => changeModel(true);
$("close-model").onclick = () => modelDialog.close();
modelDialog.oncancel = e => { if ($("model-fields").disabled) e.preventDefault(); };
modelDialog.onclose = () => { $("model-key").value = ""; };
request("GET", "/model").then(showActiveModel).catch(e => showError(e.message));
