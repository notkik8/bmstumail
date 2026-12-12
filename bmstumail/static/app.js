'use strict';
const byId = id => document.getElementById(id);
const form = byId('form'), notice = byId('notice'), button = byId('submit');
const init = new URLSearchParams(location.hash.slice(1)).get('tgWebAppData');
const ticket = new URLSearchParams(location.search).get('ticket');
history.replaceState(null, '', '/');
byId('host').textContent = location.hostname;
if (!init || !ticket) {
  notice.textContent = 'Для подключения нажми /connect в личном чате с ботом и открой новую форму в Telegram.';
} else {
  form.hidden = false;
}
const messages = {
  400: 'Проверь логин и пароль. Поддерживаются только адреса @student.bmstu.ru.',
  401: 'Сервер отклонил вход. Проверь основной логин и доступ к IMAP. Повторить можно через 30 секунд.',
  403: 'Ссылка недействительна. Вернись в чат и нажми /connect.',
  409: 'Ящик уже подключён. Проверь /status в чате.',
  429: 'Подожди 30 секунд перед следующей попыткой.',
  503: 'Почтовый сервер временно недоступен. Попробуй позже.'
};
form.addEventListener('submit', async event => {
  event.preventDefault();
  if (button.disabled) return;
  button.disabled = true;
  notice.textContent = 'Проверяю подключение к почте…';
  try {
    const result = await fetch('/connect', {
      method: 'POST', headers: {'Content-Type': 'application/json'}, redirect: 'error',
      body: JSON.stringify({ticket, init, address: byId('address').value, password: byId('password').value})
    });
    if (result.ok) {
      form.reset();
      form.hidden = true;
      byId('lead').textContent = 'Почта подключена. Можно закрыть окно и вернуться в чат.';
      notice.textContent = '';
    } else {
      notice.textContent = messages[result.status] || 'Не удалось подключиться. Проверь /status в чате.';
    }
  } catch {
    notice.textContent = 'Нет связи с ботом. Проверь /status в чате.';
  } finally {
    byId('password').value = '';
    button.disabled = false;
    notice.scrollIntoView({block: 'nearest'});
  }
});
