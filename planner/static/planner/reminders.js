// Browser notifications, switched on for each account in each browser. They only work while a page is open.
(() => {
  const {user, url} = document.currentScript.dataset;
  const enabledKey = `reminders-on-${user}`;
  const shownKey = `reminders-shown-${user}`;
  const supported = 'Notification' in window && window.isSecureContext;
  const read = key => { try { return localStorage.getItem(key); } catch { return null; } };
  const write = (key, value) => { try { localStorage.setItem(key, value); return true; } catch { return false; } };
  const active = () => supported && Notification.permission === 'granted' && read(enabledKey) === '1';

  const show = item => {
    const note = new Notification(item.title, {body: item.body, tag: item.id});
    note.onclick = () => { window.focus(); window.location.assign(item.url); };
  };

  const check = async () => {
    if (!active()) return;
    try {
      const response = await fetch(url, {headers: {Accept: 'application/json'}});
      if (!response.ok || response.redirected) return;
      const {items} = await response.json();
      let shown = JSON.parse(read(shownKey) || '[]');
      for (const item of items) {
        if (shown.includes(item.id)) continue;
        show(item);
        shown = [...shown, item.id].slice(-200);
        write(shownKey, JSON.stringify(shown));
      }
    } catch { /* offline or not allowed here: try again at the next check */ }
  };

  const panel = document.getElementById('reminders');
  if (panel) {
    const button = panel.querySelector('button');
    const status = panel.querySelector('[role=status]');
    const update = () => {
      button.hidden = !supported || Notification.permission === 'denied';
      button.textContent = active() ? '關閉通知' : '開啟通知';
      status.textContent = !supported ? '這個瀏覽器或網址不支援通知。'
        : Notification.permission === 'denied' ? '瀏覽器已封鎖這個網站的通知，請先在瀏覽器的網站設定中允許。'
        : active() ? '這個瀏覽器已開啟通知。' : '這個瀏覽器還沒開啟通知。';
    };
    button.addEventListener('click', async () => {
      if (active()) {
        write(enabledKey, '0');
        update();
        return;
      }
      if (await Notification.requestPermission() === 'granted') {
        write(enabledKey, '1');
        try {
          new Notification('已開啟通知', {body: '讀書時段開始前 10 分鐘，以及期限前 24 小時和 3 小時會提醒你。', tag: 'reminders-on'});
        } catch {
          write(enabledKey, '0');
          update();
          status.textContent = '這個瀏覽器不支援由網頁顯示通知，請改用電腦的瀏覽器。';
          return;
        }
        check();
      }
      update();
    });
    update();
  }

  check();
  setInterval(check, 60000);
})();
