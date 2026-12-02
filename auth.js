const form = document.getElementById('auth-form');
const error = document.getElementById('auth-error');
const submit = document.getElementById('auth-submit');
const submitLabel = document.getElementById('auth-submit-label');
const username = document.getElementById('auth-username');
const password = document.getElementById('auth-password');
const confirm = document.getElementById('auth-confirm');
const fields = document.getElementById('register-fields');
const tabs = [...document.querySelectorAll('.auth-tabs a')];
const csrf = document.querySelector('meta[name="csrf-token"]').content;
let mode = document.body.dataset.initialMode;

function buttonLabel() {
  return mode === 'register' ? 'Создать аккаунт' : 'Войти';
}

function showError(message) {
  error.textContent = message;
  error.hidden = !message;
}

function switchMode(next) {
  mode = next;
  const registering = mode === 'register';
  tabs.forEach(tab => {
    if (tab.dataset.mode === mode) tab.setAttribute('aria-current', 'page');
    else tab.removeAttribute('aria-current');
  });

  document.title = (registering ? 'Регистрация' : 'Вход') + ' — Sentiment';
  document.getElementById('auth-title').textContent = registering ? 'Создать аккаунт' : 'Вход в аккаунт';
  fields.hidden = fields.disabled = !registering;
  document.getElementById('confirm-wrap').hidden = confirm.disabled = !registering;
  confirm.required = registering;
  document.getElementById('password-hint').hidden = !registering;
  password.autocomplete = registering ? 'new-password' : 'current-password';
  if (registering) {
    username.minLength = 3;
    username.maxLength = 30;
    password.minLength = 8;
    password.setAttribute('aria-describedby', 'password-hint');
  } else {
    username.removeAttribute('minlength');
    username.removeAttribute('maxlength');
    password.removeAttribute('minlength');
    password.removeAttribute('aria-describedby');
  }
  form.reset();
  submitLabel.textContent = buttonLabel();
  showError('');
}

tabs.forEach(tab => tab.addEventListener('click', event => {
  if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  if (submit.disabled || tab.dataset.mode === mode) return;
  history.pushState(null, '', tab.href);
  switchMode(tab.dataset.mode);
}));
window.addEventListener('popstate', () => {
  const next = new URLSearchParams(location.search).get('mode');
  switchMode(next === 'register' ? 'register' : 'login');
});

form.addEventListener('submit', async event => {
  event.preventDefault();
  if (submit.disabled) return;
  showError('');
  const payload = Object.fromEntries(new FormData(form));
  payload.username = payload.username.trim();
  if (mode === 'register') {
    payload.last_name = payload.last_name.trim();
    payload.first_name = payload.first_name.trim();
    if (payload.password !== payload.confirm) {
      showError('Пароли не совпадают.');
      confirm.focus();
      return;
    }
  }

  submit.disabled = true;
  submitLabel.textContent = 'Подождите…';
  try {
    const response = await fetch(form.dataset[mode], {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf },
      body: JSON.stringify(payload),
    });
    const data = await response.json().catch(() => null);
    if (!response.ok || !data?.ok) {
      showError(data?.error || 'Сервер не смог обработать запрос. Попробуйте ещё раз.');
      return;
    }
    location.assign(document.body.dataset.homeUrl);
  } catch {
    showError('Не удалось связаться с приложением. Попробуйте ещё раз.');
  } finally {
    submit.disabled = false;
    submitLabel.textContent = buttonLabel();
  }
});
