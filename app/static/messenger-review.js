const page = document.getElementById('page');
const challenge = document.getElementById('challenge');
const messages = document.getElementById('messages');
const statusText = document.getElementById('status');
const refresh = document.getElementById('refresh');

async function request(path, payload) {
  const options = payload ? {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Adswise-Review': '1' },
    body: JSON.stringify(payload),
  } : {};
  const response = await fetch(path, { ...options, credentials: 'same-origin', cache: 'no-store' });
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'The request failed.');
  return data;
}

function renderMessage({id, body, reply}) {
  const article = document.createElement('article');
  const incoming = document.createElement('p');
  incoming.textContent = 'Incoming test message: ' + body;
  article.append(incoming);
  if (reply) {
    const result = document.createElement('p');
    result.textContent = 'Reply (' + reply.status + '): ' + reply.body;
    article.append(result);
    return article;
  }
  const form = document.createElement('form');
  form.innerHTML = '<label>Reply<textarea rows="3" maxlength="500" required></textarea></label>' +
    '<button type="submit">Send reply</button>';
  const input = form.querySelector('textarea');
  const button = form.querySelector('button');
  form.addEventListener('submit', async event => {
    event.preventDefault();
    const text = input.value.trim();
    if (!text || refresh.disabled) return;
    refresh.disabled = button.disabled = true;
    input.readOnly = true;
    statusText.textContent = 'Sending reply…';
    try {
      await request('/review/messenger/reply', {message_id: id, text});
      await loadInbox();
    } catch (error) {
      statusText.textContent = error.message;
    } finally {
      refresh.disabled = button.disabled = false;
      input.readOnly = false;
    }
  });
  article.append(form);
  return article;
}

async function loadInbox() {
  statusText.textContent = 'Loading the test inbox…';
  refresh.disabled = true;
  try {
    const data = await request('/review/messenger/messages');
    page.href = 'https://m.me/' + encodeURIComponent(data.page_id);
    challenge.textContent = data.challenge;
    messages.replaceChildren(...data.messages.map(renderMessage));
    statusText.textContent = data.messages.length ? '' : 'No test messages yet.';
  } catch (error) {
    statusText.textContent = error.message;
  } finally {
    refresh.disabled = false;
  }
}

refresh.addEventListener('click', loadInbox);
loadInbox();
