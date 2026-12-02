const $ = id => document.getElementById(id);
const csrf = document.querySelector('meta[name="csrf-token"]').content;
const input = $('text');
const go = $('go');
const clear = $('clear');
const examples = [...document.querySelectorAll('[data-text]')];
const navigation = [...document.querySelectorAll('[data-view]')];
const historyFilters = $('history-filters');
const historyFields = $('history-fields');
const historyQuery = $('history-query');
const clearHistory = $('clear-history');
const historyDialog = $('history-dialog');
const profileForm = $('profile-form');
const profileEdit = $('profile-edit');
const profileSave = $('profile-save');
const profileCancel = $('profile-cancel');
const profileFeedback = $('profile-feedback');
const profileFields = ['profile-first-name', 'profile-last-name', 'profile-birth-year'].map($);
const textLimit = 4000;
const number = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 1 });

const tones = {
  'Положительная': { style: 'positive', mark: '+', description: 'В тексте преобладает положительная окраска.' },
  'Отрицательная': { style: 'negative', mark: '−', description: 'В тексте преобладает отрицательная окраска.' },
  'Нейтральная': { style: 'neutral', mark: '≈', description: 'Явная эмоциональная окраска не обнаружена.' },
};
const views = {
  analyze: ['Анализ тональности', 'Определите эмоциональную окраску русскоязычного текста.'],
  history: ['История анализов', 'Находите сохранённые тексты по словам, периоду и тональности.'],
  profile: ['Мой профиль', 'Данные вашей учётной записи.'],
};
const modelLabels = {
  pending: 'Готово к анализу',
  model: 'Модель загружена',
  fallback: 'Словарный режим',
  working: 'Выполняется анализ…',
  unknown: 'Статус модели недоступен',
};
let historyPage = 1;
let historyPages = 1;
let appliedFilters = { q: '', days: 'all', sentiment: 'all' };
let historyRequest;
let deletingHistory = false;
let statusVersion = 0;

function message(id, text = '') {
  $(id).textContent = text;
  $(id).hidden = !text;
}

async function api(url, { method = 'GET', body, signal } = {}) {
  const headers = {};
  if (method !== 'GET') headers['X-CSRF-Token'] = csrf;
  if (body !== undefined) headers['Content-Type'] = 'application/json';

  let response;
  try {
    response = await fetch(url, {
      credentials: 'same-origin', method, headers, signal,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch (error) {
    if (signal?.aborted) throw error;
    throw new Error('Не удалось связаться с приложением. Попробуйте ещё раз.');
  }

  const data = await response.json().catch(() => null);
  if (response.status === 401) {
    location.assign(document.body.dataset.loginUrl);
    throw new Error('Войдите в учётную запись.');
  }
  if (!response.ok || !data) {
    throw new Error(data?.error || 'Сервер не смог обработать запрос. Попробуйте ещё раз.');
  }
  return data;
}

function setModelStatus(mode) {
  $('model-status').dataset.mode = mode;
  $('status').textContent = modelLabels[mode] || modelLabels.unknown;
}

async function refreshModelStatus() {
  const version = ++statusVersion;
  try {
    const data = await api('/api/status?load=0');
    if (version === statusVersion) setModelStatus(data.mode);
  } catch {
    if (version === statusVersion) setModelStatus('unknown');
  }
}

function countText() {
  const length = [...input.value.trim()].length;
  $('count').textContent = length + ' / ' + textLimit;
  $('count').dataset.overLimit = String(length > textLimit);
  input.setAttribute('aria-invalid', String(length > textLimit));
  return length;
}

function formatPercent(value) {
  return number.format(value) + ' %';
}

function toneFor(sentiment) {
  return Object.hasOwn(tones, sentiment) ? tones[sentiment] : tones['Нейтральная'];
}

function showResult(item) {
  const tone = toneFor(item.sentiment);
  $('output').className = 'result-content ' + tone.style;
  $('result-mark').textContent = tone.mark;
  $('sentiment').textContent = item.sentiment;
  $('result-description').textContent = tone.description;
  $('confidence').textContent = formatPercent(item.confidence);
  $('bar').value = item.confidence;
  $('method').textContent = item.method;
  $('created').textContent = item.created;
  $('empty').hidden = true;
  $('output').hidden = false;
  $('result-announcement').textContent = item.sentiment + ' тональность. Оценка уверенности ' + formatPercent(item.confidence) + '.';
}

function analysisPending(pending) {
  go.disabled = clear.disabled = input.readOnly = pending;
  examples.forEach(button => { button.disabled = pending; });
  $('go-label').textContent = pending ? 'Анализируем…' : 'Анализировать';
}

$('analysis-form').addEventListener('submit', async event => {
  event.preventDefault();
  if (go.disabled) return;
  message('error');
  const length = countText();
  if (length === 0 || length > textLimit) {
    input.setAttribute('aria-invalid', 'true');
    message('error', length === 0 ? 'Введите текст для анализа.' : 'Максимальная длина текста — 4000 символов.');
    input.focus();
    return;
  }

  analysisPending(true);
  statusVersion++;
  setModelStatus('working');
  try {
    const data = await api('/api/analyze', { method: 'POST', body: { text: input.value } });
    showResult(data);
    if (!$('history').hidden && !deletingHistory) refreshHistory(1);
  } catch (error) {
    message('error', error.message);
  } finally {
    analysisPending(false);
    refreshModelStatus();
  }
});

input.addEventListener('input', () => {
  countText();
  message('error');
});
input.addEventListener('keydown', event => {
  if ((event.ctrlKey || event.metaKey) && event.key === 'Enter' && !event.isComposing) {
    event.preventDefault();
    if (!go.disabled) $('analysis-form').requestSubmit();
  }
});
clear.addEventListener('click', () => {
  input.value = '';
  countText();
  message('error');
  $('empty').hidden = false;
  $('output').hidden = true;
  $('result-announcement').textContent = '';
  input.focus();
});
examples.forEach(button => button.addEventListener('click', () => {
  input.value = button.dataset.text;
  countText();
  message('error');
  input.focus();
}));

navigation.forEach(button => button.addEventListener('click', () => {
  if (button.classList.contains('active')) return;
  const view = button.dataset.view;
  navigation.forEach(item => {
    const active = item === button;
    item.classList.toggle('active', active);
    if (active) item.setAttribute('aria-current', 'page');
    else item.removeAttribute('aria-current');
    $(item.dataset.view).hidden = !active;
  });
  const [title, description] = views[view];
  $('title').textContent = title;
  $('view-description').textContent = description;
  $('title').focus();
  if (view === 'history') refreshHistory(1);
}));

function element(tag, className, text) {
  const node = document.createElement(tag);
  node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function historyRow(item) {
  const entry = element('article', 'history-row');
  const body = document.createElement('div');
  const text = element('p', 'history-text', item.text);
  const characters = [...item.text];
  if (characters.length > 260) {
    const details = element('details', 'history-details');
    const preview = characters.slice(0, 260).join('') + '…';
    details.append(element('summary', 'history-text', preview), text);
    body.append(details);
  } else {
    body.append(text);
  }
  body.append(element('p', 'history-date', item.created));

  const meta = element('div', 'history-meta');
  meta.append(
    element('span', 'tone-chip ' + toneFor(item.sentiment).style, item.sentiment),
    element('span', 'history-confidence', 'Уверенность ' + formatPercent(item.confidence)),
  );
  entry.append(body, meta);
  return entry;
}

async function refreshHistory(page) {
  if (deletingHistory) return;
  historyRequest?.abort();
  const controller = new AbortController();
  historyRequest = controller;
  const list = $('history-list');
  list.setAttribute('aria-busy', 'true');
  list.replaceChildren();
  $('history-total').textContent = 'Загружаем историю…';
  $('history-pagination').hidden = true;
  clearHistory.disabled = true;
  message('history-error');

  try {
    const params = new URLSearchParams({ ...appliedFilters, page: String(page) });
    const data = await api('/api/history?' + params, { signal: controller.signal });
    if (controller.signal.aborted) return;
    if (data.page > data.pages) {
      refreshHistory(data.pages);
      return;
    }

    historyPage = data.page;
    historyPages = data.pages;
    $('history-total').textContent = 'Найдено записей: ' + number.format(data.total);
    clearHistory.disabled = false;
    if (data.items.length) {
      list.append(...data.items.map(historyRow));
    } else {
      const filtered = appliedFilters.q || appliedFilters.days !== 'all' || appliedFilters.sentiment !== 'all';
      const emptyText = filtered ? 'По заданным условиям ничего не найдено.' : 'История пока пуста.';
      list.append(element('p', 'history-empty', emptyText));
    }

    $('history-pagination').hidden = data.pages <= 1;
    $('history-page').textContent = 'Страница ' + data.page + ' из ' + data.pages;
    $('history-prev').disabled = data.page <= 1;
    $('history-next').disabled = data.page >= data.pages;
  } catch (error) {
    if (!controller.signal.aborted) {
      $('history-total').textContent = '';
      message('history-error', error.message);
    }
  } finally {
    if (historyRequest === controller) list.removeAttribute('aria-busy');
  }
}

function applyHistoryFilters() {
  if (deletingHistory) return;
  appliedFilters = Object.fromEntries(new FormData(historyFilters));
  appliedFilters.q = appliedFilters.q.trim();
  refreshHistory(1);
}

historyFilters.addEventListener('submit', event => {
  event.preventDefault();
  applyHistoryFilters();
});
historyFilters.querySelectorAll('select').forEach(select => {
  select.addEventListener('change', applyHistoryFilters);
});
historyQuery.addEventListener('input', () => {
  if (!historyQuery.value.trim() && appliedFilters.q) applyHistoryFilters();
});
$('history-reset').addEventListener('click', () => {
  historyFilters.reset();
  applyHistoryFilters();
});
$('history-prev').addEventListener('click', () => {
  if (historyPage > 1) refreshHistory(historyPage - 1);
});
$('history-next').addEventListener('click', () => {
  if (historyPage < historyPages) refreshHistory(historyPage + 1);
});
clearHistory.addEventListener('click', () => {
  historyDialog.returnValue = '';
  historyDialog.showModal();
});
historyDialog.addEventListener('close', async () => {
  if (historyDialog.returnValue !== 'delete' || deletingHistory) return;
  deletingHistory = true;
  clearHistory.disabled = historyFields.disabled = true;
  $('history-prev').disabled = $('history-next').disabled = true;
  message('history-error');
  const previousTotal = $('history-total').textContent;
  $('history-total').textContent = 'Очищаем историю…';
  try {
    await api('/api/history', { method: 'DELETE' });
  } catch (error) {
    $('history-total').textContent = previousTotal;
    message('history-error', error.message);
    clearHistory.disabled = false;
    $('history-prev').disabled = historyPage <= 1;
    $('history-next').disabled = historyPage >= historyPages;
    return;
  } finally {
    deletingHistory = false;
    historyFields.disabled = false;
  }
  refreshHistory(1);
});

function setProfileEditing(editing) {
  profileForm.reset();
  profileForm.hidden = !editing;
  profileEdit.hidden = $('profile-details').hidden = editing;
  message('profile-error');
  if (!$('profile').hidden) (editing ? profileFields[0] : profileEdit).focus();
}

profileEdit.addEventListener('click', () => {
  profileFeedback.textContent = '';
  setProfileEditing(true);
});
profileCancel.addEventListener('click', () => setProfileEditing(false));

profileForm.addEventListener('submit', async event => {
  event.preventDefault();
  if (profileSave.disabled) return;
  const [firstName, lastName, birthYear] = profileFields;
  profileFeedback.textContent = 'Сохраняем изменения…';
  message('profile-error');
  profileSave.disabled = profileCancel.disabled = true;
  profileFields.forEach(field => { field.readOnly = true; });
  try {
    const profile = await api('/api/profile', {
      method: 'PATCH',
      body: {
        first_name: firstName.value.trim(),
        last_name: lastName.value.trim(),
        birth_year: birthYear.value,
      },
    });
    firstName.defaultValue = profile.first_name;
    lastName.defaultValue = profile.last_name;
    birthYear.defaultValue = profile.birth_year;
    const name = profile.first_name + ' ' + profile.last_name;
    const initials = ([...profile.first_name][0] + [...profile.last_name][0]).toUpperCase();
    $('username').textContent = $('profile-name').textContent = name;
    $('user-avatar').textContent = $('profile-avatar').textContent = initials;
    $('profile-year').textContent = profile.birth_year;
    setProfileEditing(false);
    profileFeedback.textContent = 'Изменения сохранены.';
  } catch (error) {
    profileFeedback.textContent = '';
    message('profile-error', error.message);
  } finally {
    profileSave.disabled = profileCancel.disabled = false;
    profileFields.forEach(field => { field.readOnly = false; });
  }
});

$('logout').addEventListener('click', async () => {
  $('logout').disabled = true;
  message('workspace-error');
  try {
    await api('/api/auth/logout', { method: 'POST' });
    location.assign(document.body.dataset.loginUrl);
  } catch (error) {
    message('workspace-error', error.message);
    $('logout').disabled = false;
  }
});

countText();
refreshModelStatus();
