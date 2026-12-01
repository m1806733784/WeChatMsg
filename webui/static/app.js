/* ═══════════════ 流忆 WebUI 前端逻辑 ═══════════════ */
const $ = (sel) => document.querySelector(sel);
const msgScroll = $('#msgScroll');
const msgList = $('#msgList');
const sessionList = $('#sessionList');

let currentSession = null;   // {username, name}
let dateJump = '';           // 日历跳转的日期（'YYYY-MM-DD'），非空时翻页以该日为锚点向两侧延伸
const uiAccount = { lastWxid: '', lastRunning: null };  // 账号/登录态跟踪（切换检测）
let nextBefore = 0;          // 分页游标（向更早翻页）
let dateAfter = 0;           // 分页游标（向更新翻页，仅日历跳转后启用）
let atLatest = true;         // 当前是否在最新消息底部
let loading = false;
let loadingNew = false;      // 向下翻页加载中（与向上翻页互不阻塞判断）
let sessions = [];
let lastRenderedTs = 0;
let unreadSet = new Set();   // 同步后有新消息的会话
let syncStatus = null;
let defaultExportRoot = '';   // 服务端生效的导出根目录（设置项为空时即默认目录）
let customExportDir = '';     // UI 里自定义的导出根目录（空 = 未自定义）
let calendarDates = new Set(); // 有聊天记录的日期 'YYYY-MM-DD'
let calYear, calMonth;         // 日历当前显示的年月
let calSelected = '';

/* ═══════════ 显示模式（浅色 / 深色） ═══════════ */
function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  try { localStorage.setItem('liuyi-theme', theme); } catch (e) { /* 忽略 */ }
}
applyTheme(document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light');
$('#themeFab').onclick = () => {
  applyTheme(document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark');
};

/* ═══════════ 工具 ═══════════ */
function toast(text, ms = 2600) {
  const el = $('#toast');
  el.textContent = text;
  el.style.display = 'block';
  requestAnimationFrame(() => el.classList.add('show'));
  clearTimeout(el._t);
  el._t = setTimeout(() => { el.classList.remove('show'); setTimeout(() => el.style.display = 'none', 250); }, ms);
}

function esc(s) {
  const div = document.createElement('div');
  div.textContent = s == null ? '' : String(s);
  return div.innerHTML;
}

function fmtDivider(ts) {
  const d = new Date(ts * 1000);
  const now = new Date();
  const yd = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const hm = (t) => `${String(t.getHours()).padStart(2, '0')}:${String(t.getMinutes()).padStart(2, '0')}`;
  if (d >= yd) return hm(d);
  if (d >= new Date(yd - 86400000)) return '昨天 ' + hm(d);
  const ymd = `${d.getFullYear()}/${d.getMonth() + 1}/${d.getDate()}`;
  return d >= new Date(yd - 6 * 86400000)
    ? `${['周日','周一','周二','周三','周四','周五','周六'][d.getDay()]} ${hm(d)}`
    : ymd;
}

function fmtClock(sec) {
  if (!sec) return '';
  const diff = Date.now() / 1000 - sec;
  if (diff < 60) return '刚刚';
  if (diff < 3600) return Math.floor(diff / 60) + ' 分钟前';
  const d = new Date(sec * 1000);
  const now = new Date();
  if (d.toDateString() === now.toDateString()) return '今天 ' + d.toTimeString().slice(0, 5);
  return `${d.getMonth() + 1}/${d.getDate()} ${d.toTimeString().slice(0, 5)}`;
}

const DEFAULT_AVATAR = 'data:image/svg+xml;utf8,' + encodeURIComponent(
  '<svg xmlns="http://www.w3.org/2000/svg" width="80" height="80"><rect width="80" height="80" rx="12" fill="#dcdee2"/><circle cx="40" cy="32" r="15" fill="#fff"/><path d="M14 70c3-16 14-24 26-24s23 8 26 24z" fill="#fff"/></svg>');

const PLAY_SVG = '<svg viewBox="0 0 24 24" width="18" height="18" fill="#fff"><path d="M8 5.5v13l11-6.5z"/></svg>';

/* ═══════════ 同步 ═══════════ */
async function loadSyncStatus() {
  try {
    const res = await fetch('/api/sync/status');
    syncStatus = await res.json();
    renderSyncStatus();
  } catch { /* 服务暂不可达 */ }
}

function renderSyncStatus() {
  const s = syncStatus || {};
  const pill = $('#connPill');
  if (s.wechat_running) { pill.className = 'conn-pill ok'; $('#connText').textContent = '微信已登录'; }
  else { pill.className = 'conn-pill bad'; $('#connText').textContent = '微信未登录'; }
  pill.title = s.wechat_running ? '微信连接状态' : '微信未登录，点击重新检测';

  /* ── 左上角：当前账号头像 + 昵称（服务端有占位兜底） ── */
  const me = s.me || {};
  const meName = $('#meName');
  const displayName = me.name || me.wxid || '微信用户';
  meName.textContent = displayName;
  meName.title = me.wxid && me.wxid !== displayName ? `${displayName}（${me.wxid}）` : displayName;
  const av = $('#meAvatar');
  if (me.wxid && av.dataset.wxid !== me.wxid) {
    av.dataset.wxid = me.wxid;
    av.src = `/api/avatar/${encodeURIComponent(me.wxid)}`;
    av.title = displayName;
    av.style.display = '';
    $('#meAvatarFallback').style.display = 'none';
  } else if (!me.wxid && av.dataset.wxid !== '') {
    av.dataset.wxid = '';
    av.removeAttribute('src');
    av.style.display = 'none';
    const fb = $('#meAvatarFallback');
    fb.textContent = displayName[0] || '微';
    fb.style.display = 'flex';
  }

  $('#autoChk').checked = !!s.auto;
  $('#ghChk').checked = s.sync_gh !== false;
  $('#autoCleanChk').checked = !!s.auto_clean;
  $('#intervalSel').value = String(s.interval || 60);
  $('#intervalRow').classList.toggle('hidden', !s.auto);
  // 导出根目录（输入框正在编辑时不回填，避免打断输入）
  if (s.export_dir) {
    defaultExportRoot = s.export_dir;
    if (document.activeElement !== $('#expDirSetting')) {
      $('#expDirSetting').value = customExportDir;
      $('#expDirHint').textContent = '当前：' + s.export_dir;
      $('#expDirHint').title = s.export_dir;      // 悬停看全路径
    }
    $('#expOut').placeholder = `默认：${s.export_dir}/联系人(微信号)/output`;
    $('#expOut').title = `zip 输出文件夹（留空用默认）\n默认位置：${s.export_dir}/联系人(微信号)/output`;
  }

  const btn = $('#btnSync');
  btn.disabled = !!s.running;
  btn.classList.toggle('busy', !!s.running);
  btn.querySelector('span').textContent = s.running ? '同步中…' : '立即同步';

  const meta = $('#syncMeta');
  if (s.running) {
    meta.textContent = '正在同步微信数据…';
    meta.classList.remove('clickable');
  } else if (s.last_sync) {
    const r = s.last_result || {};
    const n = r.sessions_total ?? (r.sessions || []).length;
    meta.innerHTML = n
      ? `<span class="new-tag">NEW</span>上次同步 ${fmtClock(s.last_sync)} · ${n} 个会话更新 <u>详情</u>`
      : `上次同步 ${fmtClock(s.last_sync)} · 已是最新`;
    meta.classList.toggle('clickable', !!n);
  }

  /* ── 账号切换 / 未登录清空 ── */
  // 切换中：会话区提示（数据源尚未切换完成，不改动现有内容）
  if (s.switching) {
    meta.textContent = '检测到账号切换，正在加载新账号数据…';
  }
  // 账号已切换（后端 me_wxid 变化）：清空聊天窗并重载新账号会话
  if (s.me_wxid && uiAccount.lastWxid && s.me_wxid !== uiAccount.lastWxid) {
    currentSession = null;
    sessions = [];
    msgList.innerHTML = '';
    $('#chatTitle').textContent = '选择一个会话';
    $('#chatSub').textContent = '';
    $('#chatEmpty').classList.remove('hidden');
    $('#btnCalendar').disabled = true;
    $('#btnExport').disabled = true;
    unreadSet.clear();
    $('#searchInput').value = '';
    loadSessions();
    if (s.account_error) toast('账号切换失败：' + s.account_error, 5000);
    else toast('已切换账号，正在显示新账号的聊天记录');
  }
  uiAccount.lastWxid = s.me_wxid || uiAccount.lastWxid;

  // 微信未登录：清空界面上的聊天记录（接口已返回空，这里同步清 UI）
  if (!s.wechat_running && (sessions.length || currentSession)) {
    currentSession = null;
    sessions = [];
    sessionList.innerHTML = '<div class="empty-mini">微信未登录，聊天记录已隐藏（重新登录后自动恢复）</div>';
    msgList.innerHTML = '';
    $('#chatTitle').textContent = '选择一个会话';
    $('#chatSub').textContent = '';
    $('#chatEmpty').classList.remove('hidden');
    $('#btnCalendar').disabled = true;
    $('#btnExport').disabled = true;
    unreadSet.clear();
  }
  // 重新登录（且账号未变）：自动恢复会话列表
  if (s.wechat_running && uiAccount.lastRunning === false && !s.switching) {
    loadSessions();
  }
  uiAccount.lastRunning = !!s.wechat_running;
}

async function manualSync() {
  const btn = $('#btnSync');
  btn.disabled = true; btn.classList.add('busy');
  btn.querySelector('span').textContent = '同步中…';
  $('#syncMeta').textContent = '正在同步微信数据…（首次约半分钟）';
  try {
    const res = await fetch('/api/sync', { method: 'POST' });
    const r = await res.json();
    if (r.running) { toast('同步正在进行中，请稍候'); return; }
    if (r.error) { toast('同步失败：' + r.error, 4000); return; }
    // 标记有新消息的会话
    (r.sessions || []).forEach(x => unreadSet.add(x.username));
    await loadSessions();
    await loadSyncStatus();
    const n = r.sessions_total ?? (r.sessions || []).length;
    if (n) {
      toast(`同步完成：${n} 个会话有新消息` + (r.skipped ? `（${r.skipped} 个数据库同步失败已跳过，下次同步自动补上）` : ''), r.skipped ? 6000 : 2600);
      showSyncResult(r);
      // 当前打开的会话若有更新则刷新
      if (currentSession && unreadSet.has(currentSession.username)) openSession(currentSession, true);
      unreadSet.clear();
      const kw = $('#searchInput').value.trim().toLowerCase();
      renderSessions(!kw ? sessions : sessions.filter(
        s => s.name.toLowerCase().includes(kw) || s.username.toLowerCase().includes(kw)));
    } else {
      toast(r.changed ? '同步完成，暂无新消息' : '已是最新，无需同步');
    }
  } catch (e) {
    toast('同步失败：' + e.message, 4000);
  } finally {
    loadSyncStatus();
  }
}

const KIND_LABEL = { contact: '好友', chatroom: '群聊', gh: '公众号', system: '系统通知' };
const KIND_ORDER = ['contact', 'chatroom', 'gh', 'system'];

function kindTag(kind) {
  return KIND_LABEL[kind] ? `<span class="k-tag k-${kind}">${KIND_LABEL[kind]}</span>` : '';
}

function showSyncResult(r) {
  const body = $('#srBody');
  const ss = r.sessions || [];
  const total = r.sessions_total ?? ss.length;   // 有聊天更新的联系人数
  const kinds = r.kinds || {};
  let html = `<div class="sr-stat">`;
  if (total) html += `<span class="sr-chip">更新 <b>${total}</b> 位联系人的聊天记录</span>`;
  // 分类明细：好友 / 群聊 / 公众号 / 系统通知（为 0 的不显示）
  KIND_ORDER.filter(k => kinds[k]).forEach(k => {
    html += `<span class="sr-chip sr-chip-${k}">${KIND_LABEL[k]} <b>${kinds[k]}</b></span>`;
  });
  if (r.skipped) {
    html += `<span class="sr-chip sr-chip-skip">跳过 <b>${r.skipped}</b> 个</span>`;
    const files = (r.skipped_files || []).map(([f, why]) => `${f}（${why}）`).join('、');
    if (files) html += `<div class="sr-note">以下数据库本次未能同步（微信可能正在写入，已重试仍失败，下次同步自动补上）：${esc(files)}</div>`;
  }
  html += `</div>`;
  if (r.error) html += `<div class="sr-error">${esc(r.error)}</div>`;
  if (!ss.length) {
    html += '<div class="sr-empty">本次同步没有新的聊天消息</div>';
  } else {
    html += ss.map(x => `
      <div class="sr-session">
        <span class="s-name">${kindTag(x.kind)}${esc(x.name)}${x.is_new ? ' <span style="color:#07c160;font-size:11px">新会话</span>' : ''}</span>
        <span class="s-range">${esc(x.range)}</span>
      </div>`).join('');
  }
  body.innerHTML = html;
  $('#syncResultOverlay').classList.remove('hidden');
}

async function saveSyncSettings(fromGh = false) {
  // fromGh: 'gh' 公众号开关提示 | 'dir' 导出目录提示 | true/false 自动同步开关提示
  const body = { auto: $('#autoChk').checked, interval: +$('#intervalSel').value, sync_gh: $('#ghChk').checked,
                 auto_clean: $('#autoCleanChk').checked,
                 export_dir: $('#expDirSetting').value.trim() };
  const prevDir = syncStatus?.export_dir || '';
  $('#intervalRow').classList.toggle('hidden', !body.auto);
  try {
    const res = await fetch('/api/sync/settings', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const eff = await res.json();
    if (syncStatus) { syncStatus.auto = body.auto; syncStatus.interval = body.interval;
                      syncStatus.sync_gh = body.sync_gh; syncStatus.auto_clean = body.auto_clean;
                      syncStatus.export_dir = eff.export_dir; }
    // 回填生效目录：非法路径会被服务端拒绝，输入框恢复为实际生效值
    customExportDir = eff.export_dir === defaultExportRoot ? '' : eff.export_dir;
    $('#expDirSetting').value = customExportDir;
    $('#expDirHint').textContent = '当前：' + eff.export_dir;
    if (fromGh === 'gh') {
      toast(body.sync_gh ? '公众号消息同步已开启' : '公众号消息同步已关闭（已同步的历史保留）');
    } else if (fromGh === 'dir') {
      toast(prevDir === eff.export_dir ? '导出目录未变化（路径无效已忽略）' : '导出目录已更新：' + eff.export_dir, 4000);
    } else if (fromGh === 'clean') {
      toast(body.auto_clean ? '导出成功后将自动清理中间文件（zip 保留）' : '导出后清理已关闭（中间文件保留，重复导出更快）');
    } else {
      toast(body.auto ? `自动同步已开启（每 ${body.interval >= 60 ? body.interval / 60 + ' 分钟' : body.interval + ' 秒'}）` : '自动同步已关闭');
    }
  } catch {
    toast('设置保存失败');
    $('#expDirHint').textContent = '当前：' + (syncStatus?.export_dir || defaultExportRoot);
  }
}

/* 同步设置齿轮弹层 */
function toggleSyncPop(show) {
  const pop = $('#syncGearPop');
  const open = show ?? pop.classList.contains('hidden');
  pop.classList.toggle('hidden', !open);
  $('#btnSyncGear').classList.toggle('active', open);
  if (open) { renderSyncStatus(); pollEmojiPrefetch(); }
}
$('#btnSyncGear').onclick = (e) => { e.stopPropagation(); toggleSyncPop(); };
$('#syncGearPop').onclick = (e) => e.stopPropagation();
document.addEventListener('click', () => toggleSyncPop(false));

/* ═══════════ 全量预下载表情包 ═══════════ */
let emojiPreTimer = null;
async function pollEmojiPrefetch() {
  const btn = $('#emojiPreBtn'), hint = $('#emojiPreHint');
  if (!btn) return false;
  let st;
  try { st = await (await fetch('/api/emoji/prefetch/status')).json(); }
  catch (e) {
    btn.disabled = false; btn.textContent = '预下载全部表情包';
    return false;   // 请求失败：恢复 UI，不安排下一轮轮询
  }
  if (st.running) {
    btn.disabled = true;
    btn.textContent = st.total ? `下载中 ${st.done}/${st.total}` : '扫描聊天记录…';
    hint.textContent = st.total
      ? `已缓存 ${st.ok + st.skip}（新下 ${st.ok}，失败 ${st.fail}）`
      : '';
    if (!emojiPreTimer) {
      emojiPreTimer = setTimeout(() => { emojiPreTimer = null; pollEmojiPrefetch(); }, 1000);
    }
    return false;
  }
  btn.disabled = false;
  btn.textContent = '预下载全部表情包';
  if (st.total) {
    hint.textContent = `上次完成：共 ${st.total} 个，新下 ${st.ok}，已有 ${st.skip}` +
      (st.fail ? `，失败 ${st.fail}（多为 CDN 已过期）` : '');
  }
  return true;
}
$('#emojiPreBtn').onclick = async (e) => {
  e.stopPropagation();
  try {
    const r = await fetch('/api/emoji/prefetch', { method: 'POST' });
    if (!r.ok) { toast('表情预下载启动失败'); return; }
    const j = await r.json();
    if (j.ok === false) { toast(j.msg || '表情预下载已在进行中'); pollEmojiPrefetch(); return; }
    toast('表情包预下载已开始，可关闭弹窗，后台继续');
    pollEmojiPrefetch();
  } catch (err) { toast('网络错误'); }
};

/* ═══════════ 会话列表 ═══════════ */
async function loadSessions(retry = 2) {
  try {
    const res = await fetch('/api/sessions');
    sessions = await res.json();
    if (!Array.isArray(sessions)) throw new Error('bad response');
    renderSessions(sessions);
  } catch (e) {
    if (retry > 0) { setTimeout(() => loadSessions(retry - 1), 2500); return; }
    sessionList.innerHTML = '<div class="empty-mini">会话加载失败，请刷新重试</div>';
  }
}

function renderSessions(list) {
  sessionList.innerHTML = '';
  if (!list.length) {
    sessionList.innerHTML = (syncStatus && syncStatus.wechat_running === false)
      ? '<div class="empty-mini">微信未登录，聊天记录已隐藏（重新登录后自动恢复）</div>'
      : '<div class="empty-mini">没有匹配的会话</div>';
    return;
  }
  list.forEach(s => {
    const div = document.createElement('div');
    div.className = 'session-item'
      + (currentSession && s.username === currentSession.username ? ' active' : '')
      + (unreadSet.has(s.username) ? ' unread' : '');
    div.innerHTML = `
      <img class="avatar" src="${s.avatar}" onerror="this.src='${DEFAULT_AVATAR}'">
      <div class="s-info">
        <div class="s-top">
          <span class="s-name">${esc(s.name)}${s.is_chatroom ? ' <span style="color:#bbb;font-size:11px">[群]</span>' : ''}</span>
          <span class="s-time">${esc(s.time)}</span>
        </div>
        <div class="s-summary">${esc(s.summary)}</div>
      </div>`;
    div.onclick = () => openSession(s);
    sessionList.appendChild(div);
  });
}

$('#searchInput').addEventListener('input', (e) => {
  const kw = e.target.value.trim().toLowerCase();
  renderSessions(!kw ? sessions : sessions.filter(
    s => s.name.toLowerCase().includes(kw) || s.username.toLowerCase().includes(kw)));
});

/* ═══════════ 消息加载与渲染 ═══════════ */
async function openSession(s, keepScroll) {
  currentSession = s;
  nextBefore = 0;
  dateAfter = 0;
  atLatest = true;
  dateJump = '';
  lastRenderedTs = 0;
  msgList.innerHTML = '';
  unreadSet.delete(s.username);
  $('#chatTitle').textContent = s.name;
  $('#chatSub').textContent = s.username;
  $('#chatEmpty').classList.add('hidden');
  $('#btnCalendar').disabled = false;
  $('#btnExport').disabled = false;
  $('#btnLatest').classList.add('hidden');
  calSelected = '';
  document.querySelectorAll('.session-item').forEach(el => el.classList.remove('active'));
  [...sessionList.children].forEach((el, i) => {
    if (sessions[i] && sessions[i].username === s.username) el.classList.add('active');
  });
  loadCalendar();
  await loadMessages(false);
  if (!keepScroll) msgScroll.scrollTop = msgScroll.scrollHeight;
}

async function loadMessages(older) {
  if (!currentSession || loading) return;
  const cursor = nextBefore;
  if (older && !cursor) return;  // 已取尽：严禁退化成无游标的全局查询（否则会闪现最新日期的消息）
  loading = true;
  try {
    const url = `/api/messages?u=${encodeURIComponent(currentSession.username)}&num=50` +
      (older && cursor
        ? (dateJump ? `&date=${dateJump}&before=${cursor}` : `&before=${cursor}`)
        : '');
    const res = await fetch(url);
    const data = await res.json();
    nextBefore = data.next_before;
    $('#loadMore').classList.toggle('hidden', !data.has_more);
    if (!data.has_more) $('#loadMore').classList.add('hidden');

    const anchorHeight = msgScroll.scrollHeight;
    const frag = document.createDocumentFragment();
    data.messages.forEach(m => appendMessage(frag, m));
    if (older) {
      msgList.insertBefore(frag, msgList.firstChild);
      msgScroll.scrollTop = msgScroll.scrollHeight - anchorHeight;
    } else {
      msgList.appendChild(frag);
    }
  } finally {
    loading = false;
  }
}

async function jumpToDate(day) {  // day: 'YYYY-MM-DD'
  if (!currentSession) return;
  nextBefore = 0;
  dateAfter = 0;
  atLatest = false;
  dateJump = day;
  lastRenderedTs = 0;
  msgList.innerHTML = '';
  $('#loadMore').classList.add('hidden');
  const res = await fetch(`/api/messages?u=${encodeURIComponent(currentSession.username)}&date=${day}&num=50`);
  const data = await res.json();
  nextBefore = data.next_before;
  dateAfter = data.next_after || 0;
  $('#loadMore').classList.toggle('hidden', !data.has_more);
  const frag = document.createDocumentFragment();
  data.messages.forEach(m => appendMessage(frag, m));
  msgList.appendChild(frag);
  msgScroll.scrollTop = msgScroll.scrollHeight;
  $('#btnLatest').classList.remove('hidden');
  $('#calOverlay').classList.add('hidden');
}

$('#loadMore').onclick = () => loadMessages(true);

// 向下翻页：日历跳转后，滚动到底部自动加载比当前更新的消息（先当日、取尽后顺延后续日期）
async function loadNewer() {
  if (!currentSession || loadingNew || loading) return;
  if (!dateJump || !dateAfter) return;  // 非日历模式或已追平最新
  loadingNew = true;
  try {
    const url = `/api/messages?u=${encodeURIComponent(currentSession.username)}&num=50` +
      `&date=${dateJump}&after=${dateAfter}`;
    const res = await fetch(url);
    const data = await res.json();
    dateAfter = data.next_after || 0;
    if (!data.messages.length) return;
    const oldHeight = msgScroll.scrollHeight;
    const frag = document.createDocumentFragment();
    data.messages.forEach(m => appendMessage(frag, m));
    msgList.appendChild(frag);
    msgScroll.scrollTop += msgScroll.scrollHeight - oldHeight;  // 无缝续读
    if (!dateAfter) {  // 已追平最新消息，回到实时视图
      atLatest = true;
      dateJump = '';
      $('#btnLatest').classList.add('hidden');
    }
  } finally {
    loadingNew = false;
  }
}

msgScroll.addEventListener('scroll', () => {
  if (msgScroll.scrollTop < 80) loadMessages(true);
  if (msgScroll.scrollHeight - msgScroll.scrollTop - msgScroll.clientHeight < 80) loadNewer();
});
$('#btnLatest').onclick = () => currentSession && openSession(currentSession);

function timeDividerIfNeeded(frag, ts) {
  if (!lastRenderedTs || ts - lastRenderedTs > 300) {
    const div = document.createElement('div');
    div.className = 'time-divider';
    div.innerHTML = `<span>${fmtDivider(ts)}</span>`;
    frag.appendChild(div);
  }
  lastRenderedTs = ts;
}

function appendMessage(frag, m) {
  if (m.type_id === 10000 || m.type_id === 266287972401 || m.type_id === 50) {
    const row = document.createElement('div');
    row.className = 'msg-row system';
    row.innerHTML = `<div class="bubble">${esc(m.text || m.type)}</div>`;
    frag.appendChild(row);
    return;
  }
  timeDividerIfNeeded(frag, m.timestamp);

  const row = document.createElement('div');
  row.className = 'msg-row' + (m.is_sender ? ' self' : '');
  const avatar = `<img class="avatar" src="${m.avatar}" onerror="this.src='${DEFAULT_AVATAR}'">`;

  let body = '';
  const showName = (!m.is_sender && currentSession && currentSession.username.endsWith('@chatroom'))
    ? `<div class="sender-name">${esc(m.sender)}</div>` : '';

  if (m.type_id === 1) {                       // 文本
    body = `<div class="bubble">${esc(m.text)}</div>`;
  } else if (m.type_id === 244813135921) {     // 引用
    body = `<div class="bubble">${esc(m.text)}
      ${m.quote ? `<div class="quote-block"><div class="quote-sender">${esc(m.quote.sender)}</div>${esc(m.quote.text)}</div>` : ''}
    </div>`;
  } else if (m.type_id === 3) {                // 图片
    body = `<div class="bubble img-bubble">
      <img loading="lazy" src="${m.thumb || m.img}" data-full="${m.img}"
        onerror="this.onerror=null;this.replaceWith(Object.assign(document.createElement('div'),{textContent:'[图片未下载]',style:'color:#999;font-size:13px;padding:20px'}))">
    </div>`;
  } else if (m.type_id === 47) {               // 表情
    body = `<div class="bubble emoji-bubble"><img loading="lazy" src="${m.img}" onerror="this.parentElement.innerHTML='<span style=\\'color:#999\\'>[表情]</span>'"></div>`;
  } else if (m.type_id === 43) {               // 视频
    if (m.video_ok) {
      body = `<div class="bubble video-bubble">
        <video controls preload="metadata" src="${m.video}" ${m.thumb ? `poster="${m.thumb}"` : ''}
          onerror="this.onerror=null;this.outerHTML='<div class=\\'video-missing\\'><img src=\\'${m.thumb || ''}\\' onerror=\\'this.style.display=\\\"none\\\"\\'><div class=\\'vm-mask\\'><div class=\\'vm-tip\\'>浏览器无法播放该视频</div><a class=\\'vm-tip\\' style=\\'opacity:.85;font-size:12px;color:#1f7af0;text-decoration:underline\\' href=\\'${m.video}&dl=1\\'>点击下载后用本地播放器观看</a></div></div>'"></video>
      </div>`;
    } else {
      body = `<div class="bubble video-bubble">
        <div class="video-missing">
          <img loading="lazy" src="${m.thumb || ''}" onerror="this.style.minHeight='120px'">
          <div class="vm-mask">
            <div class="vm-play">${PLAY_SVG}</div>
            <div class="vm-tip">视频未在微信中下载</div>
            <div class="vm-tip" style="opacity:.75;font-size:11px">在微信聊天中点开该视频后，再同步即可播放</div>
          </div>
        </div>
      </div>`;
    }
  } else if (m.type_id === 34) {               // 语音
    const dur = m.duration || 1;
    body = `<div class="bubble voice-bubble" data-src="${m.voice}">
      <span class="voice-wave"><i></i><i></i><i></i><i></i></span>
      <span class="voice-dur">${dur}″</span>
    </div>
    ${m.voice_text ? `<div class="voice-text">转文字: ${esc(m.voice_text)}</div>` : ''}`;
  } else if (m.type_id === 25769803825) {      // 文件
    const ext = (m.file_name || '').split('.').pop().toUpperCase().slice(0, 4);
    body = `<div class="bubble"><div class="file-card">
      <div class="file-icon">${esc(ext || 'FILE')}</div>
      <div class="file-meta">
        <div class="file-name">${esc(m.file_name)}</div>
        <div class="file-size">${esc(m.file_size)}</div>
      </div>
      <a class="file-dl" href="${m.download}" download>下载</a>
    </div></div>`;
  } else if ([21474836529, 292057776177, 4294967345, 326417514545, 17179869233].includes(m.type_id)) {
    body = `<div class="bubble"><div class="link-card" ${m.href ? `data-href="${esc(m.href)}"` : ''}>
      <div class="link-title">${esc(m.title || '[链接]')}</div>
      ${m.desc ? `<div class="link-desc">${esc(m.desc)}</div>` : ''}
      ${m.href ? `<div class="link-domain">${esc(new URL(m.href, 'https://x').hostname)}</div>` : ''}
    </div></div>`;
  } else {
    body = `<div class="bubble" style="color:#8a8a8a">${esc(m.text || '[' + m.type + ']')}</div>`;
  }

  row.innerHTML = `${avatar}<div class="msg-body">${showName}${body}</div>`;
  frag.appendChild(row);
}

/* 事件委托：图片放大 / 语音 / 链接 */
msgList.addEventListener('click', (e) => {
  const img = e.target.closest('.img-bubble img');
  if (img && img.dataset.full) {
    $('#lightboxImg').src = img.dataset.full;
    $('#lightbox').classList.remove('hidden');
    return;
  }
  const voice = e.target.closest('.voice-bubble');
  if (voice) { playVoice(voice); return; }
  const link = e.target.closest('.link-card');
  if (link && link.dataset.href) window.open(link.dataset.href, '_blank');
});
$('#lightbox').onclick = () => $('#lightbox').classList.add('hidden');

let currentAudio = null;
function playVoice(el) {
  if (currentAudio) { currentAudio.pause(); currentAudio.el.classList.remove('playing'); }
  const src = el.dataset.src;
  if (currentAudio && currentAudio.src.endsWith(src)) { currentAudio = null; return; }
  const audio = new Audio(src);
  audio.el = el;
  el.classList.add('playing');
  audio.onended = () => { el.classList.remove('playing'); currentAudio = null; };
  audio.play().catch(() => toast('语音播放失败'));
  currentAudio = audio;
}

/* ═══════════ 日历 ═══════════ */
async function loadCalendar() {
  if (!currentSession) return;
  try {
    const res = await fetch(`/api/calendar?u=${encodeURIComponent(currentSession.username)}`);
    const data = await res.json();
    calendarDates = new Set(data.dates || []);
    if (!calYear) {
      const last = [...calendarDates].pop();
      const d = last ? new Date(last + 'T00:00:00') : new Date();
      calYear = d.getFullYear(); calMonth = d.getMonth();
    }
    renderCalendar();
  } catch { /* 忽略 */ }
}

function renderCalendar() {
  $('#calTitle').textContent = `${calYear}年${calMonth + 1}月`;
  const grid = $('#calGrid');
  grid.innerHTML = '';
  const first = new Date(calYear, calMonth, 1);
  const daysInMonth = new Date(calYear, calMonth + 1, 0).getDate();
  const startWeek = first.getDay();
  const today = new Date();
  const todayStr = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, '0')}-${String(today.getDate()).padStart(2, '0')}`;
  for (let i = 0; i < startWeek; i++) grid.appendChild(Object.assign(document.createElement('span'), { className: 'cal-day dim' }));
  for (let d = 1; d <= daysInMonth; d++) {
    const mm = String(calMonth + 1).padStart(2, '0'), dd = String(d).padStart(2, '0');
    const ds = `${calYear}-${mm}-${dd}`;
    const cell = document.createElement('div');
    cell.className = 'cal-day'
      + (calendarDates.has(ds) ? ' has' : '')
      + (ds === todayStr ? ' today' : '')
      + (ds === calSelected ? ' selected' : '');
    cell.textContent = d;
    cell.onclick = () => {
      calSelected = ds;
      renderCalendar();
      if (calendarDates.has(ds)) jumpToDate(ds);
      else toast('该日期没有聊天记录');
    };
    grid.appendChild(cell);
  }
}

$('#btnCalendar').onclick = () => {
  if (!currentSession) return;
  $('#calOverlay').classList.remove('hidden');
  if (!calendarDates.size) loadCalendar(); else renderCalendar();
};
$('#calOverlay').onclick = (e) => { if (e.target === e.currentTarget) e.currentTarget.classList.add('hidden'); };
$('#calPrev').onclick = () => { calMonth--; if (calMonth < 0) { calMonth = 11; calYear--; } renderCalendar(); };
$('#calNext').onclick = () => { calMonth++; if (calMonth > 11) { calMonth = 0; calYear++; } renderCalendar(); };
$('#calPrevYear').onclick = () => { calYear--; renderCalendar(); };
$('#calNextYear').onclick = () => { calYear++; renderCalendar(); };

/* ═══════════ 导出 ═══════════ */
let exportFmt = 'csv', exportDays = 30;
const expStart = $('#expStart'), expEnd = $('#expEnd'), expDateClear = $('#expDateClear');

$('#btnExport').onclick = (e) => { e.stopPropagation(); $('#exportPanel').classList.toggle('hidden'); };
document.addEventListener('click', (e) => {
  if (!e.target.closest('.export-wrap')) $('#exportPanel').classList.add('hidden');
});

function exportRangeParams() {
  // 自定义时段优先：起止都填了才生效
  if (expStart.value && expEnd.value) return `&start=${expStart.value}&end=${expEnd.value}`;
  return `&days=${exportDays}`;
}
function exportRangeText() {
  if (expStart.value && expEnd.value) {
    const [a, b] = expStart.value <= expEnd.value
      ? [expStart.value, expEnd.value] : [expEnd.value, expStart.value];
    return `自定义 ${a} ~ ${b}（含端日）`;
  }
  return exportDays > 0 ? `最近 ${exportDays} 天` : '全部记录';
}
function refreshExpTip() {
  $('#expTip').textContent = (exportFmt === 'html'
    ? 'HTML 含图片/语音/视频，打包 zip 下载；'
    : exportFmt === 'members'
      ? '导出群成员列表（wxid/群昵称/昵称），仅群聊可用；'
      : `导出为 ${exportFmt.toUpperCase()} 纯文本；`)
    + exportRangeText();
  $('#dateRange').classList.toggle('set', !!(expStart.value && expEnd.value));
  expDateClear.classList.toggle('hidden', !expStart.value && !expEnd.value);
}

$('#fmtGroup').onclick = (e) => {
  if (e.target.dataset.fmt) {
    exportFmt = e.target.dataset.fmt;
    [...$('#fmtGroup').children].forEach(b => b.classList.toggle('active', b === e.target));
    refreshExpTip();
  }
};
$('#daysGroup').onclick = (e) => {
  if (e.target.dataset.days != null) {
    exportDays = +e.target.dataset.days;
    [...$('#daysGroup').children].forEach(b => b.classList.toggle('active', b === e.target));
    expStart.value = expEnd.value = '';  // 选预设时清除自定义时段
    refreshExpTip();
  }
};
expStart.onchange = refreshExpTip;
expEnd.onchange = refreshExpTip;
expDateClear.onclick = () => { expStart.value = expEnd.value = ''; refreshExpTip(); };

/* 位置输入框：悬停始终能看到完整路径 */
$('#expOut').addEventListener('input', () => {
  const v = $('#expOut').value.trim();
  $('#expOut').title = v
    ? `zip 输出到此文件夹：${v}`
    : `zip 输出文件夹（留空用默认）\n默认位置：${defaultExportRoot}/联系人(微信号)/output`;
});

/* 浏览按钮：弹本机原生文件夹选择对话框（服务在本机运行，对话框直接呈现） */
$('#expPickDir').onclick = async () => {
  const b = $('#expPickDir');
  b.disabled = true;
  try {
    const j = await (await fetch('/api/export/pickdir')).json();
    if (j.dir) {
      $('#expOut').value = j.dir;
      $('#expOut').dispatchEvent(new Event('input'));
    } else if (j.error) {
      toast(j.error, 4000);
    }
  } catch { toast('无法打开文件夹选择器'); }
  finally { b.disabled = false; }
};

/* 设置面板-导出目录浏览按钮：选中即保存为默认导出目录 */
$('#expDirPick').onclick = async () => {
  const b = $('#expDirPick');
  b.disabled = true;
  try {
    const j = await (await fetch('/api/export/pickdir')).json();
    if (j.dir) {
      $('#expDirSetting').value = j.dir;
      saveSyncSettings('dir');
    } else if (j.error) {
      toast(j.error, 4000);
    }
  } catch { toast('无法打开文件夹选择器'); }
  finally { b.disabled = false; }
};

$('#btnDoExport').onclick = async () => {
  if (!currentSession) { toast('请先选择一个会话'); return; }
  if (exportFmt === 'members' && !currentSession.username.endsWith('@chatroom')) {
    toast('群成员导出仅支持群聊会话', 3000); return;
  }
  const btn = $('#btnDoExport');
  const u = encodeURIComponent(currentSession.username);
  try {
    if (exportFmt === 'html') { await exportHtml(btn, u); return; }
    btn.disabled = true; btn.textContent = '导出中，请稍候...';
    const url = `/api/export?u=${u}&fmt=${exportFmt}${exportRangeParams()}`;
    const res = await fetch(url);
    if (!res.ok) {
      const msg = await res.text();
      toast('导出失败: ' + msg.slice(0, 120), 5000);
      return;
    }
    const blob = await res.blob();
    const cd = res.headers.get('Content-Disposition') || '';
    const m = cd.match(/filename\*?=(?:UTF-8''|")?([^";]+)/);
    let filename = m ? decodeURIComponent(m[1]) : `导出_${Date.now()}.${exportFmt}`;
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = filename;
    a.click();
    URL.revokeObjectURL(a.href);
    toast('导出完成: ' + filename);
    $('#exportPanel').classList.add('hidden');
  } catch (err) {
    toast('导出失败: ' + err.message, 5000);
  } finally {
    btn.disabled = false; btn.textContent = '开始导出';
  }
};

/* HTML 导出：后台任务 + 悬浮框聚合轮询。
   启动任务后立即返回，进度由全局轮询器每 2 秒拉一次（单个请求，多个任务共用），
   悬浮框统一展示所有导出中的联系人，不阻塞浏览操作。 */
async function exportHtml(btn, u) {
  btn.disabled = true;
  try {
    const out = encodeURIComponent($('#expOut').value.trim());
    const r = await fetch(`/api/export/start?u=${u}${exportRangeParams()}${out ? `&out=${out}` : ''}`);
    if (!r.ok) { toast('导出失败: ' + (await r.text()).slice(0, 120), 5000); return; }
    $('#exportPanel').classList.add('hidden');
    toast('导出任务已开始，进度见右下角');
    startExportPolling();
  } catch (err) {
    toast('导出失败: ' + err.message, 5000);
  } finally {
    btn.disabled = false; btn.textContent = '开始导出';
  }
}

/* ═══════════ 导出悬浮框 ═══════════ */
let _exportPollTimer = null;
const _expDismissed = new Set();    // 用户手动关闭的任务 id

function startExportPolling() {
  if (_exportPollTimer) return;     // 已在轮询：新任务下一拍自动带上
  _exportPollTimer = setInterval(pollExportJobs, 2000);
}

async function pollExportJobs() {
  let jobs;
  try {
    jobs = await (await fetch('/api/export/progress')).json();
  } catch { return; }               // 服务短暂不可用，下拍重试
  const items = jobs.filter(j => !_expDismissed.has(j.id));
  renderExportDock(items);
  // 没有运行中的任务时停止轮询（悬浮框保留最终状态，用户可关闭）
  if (!jobs.some(j => j.status === 'running') && _exportPollTimer) {
    clearInterval(_exportPollTimer);
    _exportPollTimer = null;
  }
}

function renderExportDock(jobs) {
  const dock = $('#exportDock');
  if (!jobs.length) { dock.classList.add('hidden'); dock.innerHTML = ''; return; }
  const running = jobs.filter(j => j.status === 'running').length;
  const rows = jobs.map(j => {
    const name = esc(j.contact || j.name || '');
    if (j.status === 'running') {
      const pct = Math.min(99, Math.max(1, j.progress || 1));
      return `<div class="ed-item running">
        <div class="ed-top"><span class="ed-name">${name}</span><span class="ed-pct">${pct}%</span></div>
        <div class="ed-bar"><div class="ed-fill" style="width:${pct}%"></div></div>
      </div>`;
    }
    const st = j.status === 'done' ? '完成 ✓' : '失败';
    const err = j.status === 'error' ? `<div class="ed-err">${esc((j.error || '').slice(0, 90))}</div>` : '';
    // 完成后不自动下载：显示 zip 落盘位置，用户到文件夹里取
    const path = j.status === 'done' && j.zip
      ? `<div class="ed-err ed-path" title="${esc(j.zip)}">已输出：${esc(j.zip)}</div>` : '';
    const note = j.clean_note ? `<div class="ed-note">${esc(j.clean_note)}</div>` : '';
    return `<div class="ed-item ${j.status}">
      <div class="ed-top"><span class="ed-name">${name}</span><span class="ed-pct">${st}</span>
        <button class="ed-x" data-id="${esc(j.id)}" title="移除">×</button></div>
      ${path}${note}${err}
    </div>`;
  }).join('');
  dock.innerHTML = `<div class="ed-header">导出任务${running ? `（进行中 ${running}）` : ''}</div>${rows}`;
  dock.classList.remove('hidden');
  dock.querySelectorAll('.ed-x').forEach(b => {
    b.onclick = () => {
      _expDismissed.add(b.dataset.id);
      b.closest('.ed-item').remove();
      if (!dock.querySelector('.ed-item')) { dock.classList.add('hidden'); dock.innerHTML = ''; }
    };
  });
}

/* ═══════════ 同步控件绑定 ═══════════ */
$('#btnSync').onclick = manualSync;
$('#connPill').onclick = async () => {
  // 未登录时点击状态徽章：手动触发一次登录检测
  if (syncStatus && syncStatus.wechat_running) return;
  const pill = $('#connPill');
  if (pill.dataset.checking) return;
  pill.dataset.checking = '1';
  pill.className = 'conn-pill';
  $('#connText').textContent = '检测中…';
  try {
    const res = await fetch('/api/wechat/check', { method: 'POST' });
    const r = await res.json();
    if (syncStatus) syncStatus.wechat_running = r.wechat_running;
    renderSyncStatus();
    toast(r.wechat_running ? '已检测到微信登录' : '仍未检测到微信，请在本机登录微信后重试');
  } catch {
    renderSyncStatus();
    toast('检测失败，请稍后重试');
  } finally {
    delete pill.dataset.checking;
  }
};
$('#autoChk').onchange = saveSyncSettings;
$('#intervalSel').onchange = saveSyncSettings;
$('#ghChk').onchange = () => saveSyncSettings('gh');
$('#autoCleanChk').onchange = () => saveSyncSettings('clean');
$('#expDirSetting').onchange = () => saveSyncSettings('dir');
$('#syncMeta').onclick = () => {
  const r = syncStatus && syncStatus.last_result;
  if (r && (r.sessions || []).length) showSyncResult(r);
};
$('#srClose').onclick = () => $('#syncResultOverlay').classList.add('hidden');
$('#syncResultOverlay').onclick = (e) => {
  if (e.target === e.currentTarget) e.currentTarget.classList.add('hidden');
};

/* ═══════════ 启动 ═══════════ */
(async function boot() {
  await Promise.all([loadSessions(), loadSyncStatus()]);
  setInterval(loadSyncStatus, 8000);  // 轮询同步状态（自动同步由服务端线程执行）
})();
