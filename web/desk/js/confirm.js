/* ============================================================================
   edesk v2 · confirm.js — 确认模态。

   用途：主规格 §12.2 的电源二次密码确认（关机/重启）、通用的「是/否」
   危险操作确认，以及带单行文本输入的表单模态（批二十⑦：编辑器
   「新建文件」）。样式全部走 components.css 的 .modal-backdrop /
   .modal 类（直角、82% 实色遮罩、禁 blur，红线：不新增 token）。

   纪律：
   * 只操作 textContent / classList，永不 innerHTML（无脚本注入面）。
   * Esc、点遮罩、取消 → resolve(null)；密码框 Enter = 确认。
   * 焦点锁在模态内（focus trap），关闭时还原焦点。
   -------------------------------------------------------------------------- */

const FOCUSABLE = 'button:not([disabled]), input:not([disabled]), [tabindex]:not([tabindex="-1"])';

/**
 * 通用模态。actions: [{label, value, kind}]，kind ∈ ''|'danger'；
 * 第一个 action 是默认按钮。withPassword=true 时附密码输入框，
 * resolve 值为 {password}（确认）或 null（取消）。
 * withText=true（批二十⑥，编辑器新建文件名）附单行文本框，
 * resolve 值为 {text}（确认）或 null（取消）。
 *
 * @returns {Promise<{password: string, text: string}|null>}
 */
export function askModal({ title, body, actions, withPassword = false, withText = false,
                           textLabel = '内容', textPlaceholder = '', confirmLabel = '确定' }) {
  return new Promise((resolve) => {
    const previous = document.activeElement;

    const backdrop = document.createElement('div');
    backdrop.className = 'modal-backdrop';
    backdrop.setAttribute('role', 'dialog');
    backdrop.setAttribute('aria-modal', 'true');
    backdrop.setAttribute('aria-label', title);

    const modal = document.createElement('div');
    modal.className = 'modal';

    const h = document.createElement('h2');
    h.className = 'modal__title';
    h.textContent = title;
    modal.appendChild(h);

    if (body) {
      const p = document.createElement('p');
      p.className = 'modal__body';
      p.textContent = body;
      modal.appendChild(p);
    }

    let input = null;
    if (withPassword || withText) {
      const field = document.createElement('label');
      field.className = 'field';
      const label = document.createElement('span');
      label.className = 'field__label';
      label.textContent = withPassword ? '密码' : textLabel;
      input = document.createElement('input');
      input.className = 'input';
      input.type = withPassword ? 'password' : 'text';
      input.autocomplete = withPassword ? 'current-password' : 'off';
      if (textPlaceholder) input.placeholder = textPlaceholder;
      input.required = true;
      field.append(label, input);
      modal.appendChild(field);
    }

    const row = document.createElement('div');
    row.className = 'modal__actions';

    let settled = false;
    const done = (value) => {
      if (settled) return;
      settled = true;
      document.removeEventListener('keydown', onKey, true);
      backdrop.remove();
      if (previous && typeof previous.focus === 'function') previous.focus();
      resolve(value);
    };

    for (let i = 0; i < actions.length; i += 1) {
      const a = actions[i];
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'btn' + (a.kind === 'danger' ? ' btn--danger' : '') + (i === 0 ? '' : ' btn--sm');
      btn.textContent = a.label;
      btn.addEventListener('click', () => {
        if (a.value !== null && withPassword && input && !input.value) {
          input.focus();
          return;
        }
        // 取消哨兵是 value:null；确认回 {value, password, text}（多钮调用方靠 value 分流）
        done(a.value === null ? null : { value: a.value, password: input ? input.value : '', text: input ? input.value : '' });
      });
      row.appendChild(btn);
    }
    modal.appendChild(row);
    backdrop.appendChild(modal);

    const onKey = (ev) => {
      if (ev.key === 'Escape') {
        ev.preventDefault();
        done(null);
        return;
      }
      if (ev.key === 'Tab') {
        const list = [...modal.querySelectorAll(FOCUSABLE)];
        if (!list.length) return;
        const first = list[0];
        const last = list[list.length - 1];
        if (ev.shiftKey && document.activeElement === first) {
          ev.preventDefault();
          last.focus();
        } else if (!ev.shiftKey && document.activeElement === last) {
          ev.preventDefault();
          first.focus();
        }
      }
    };
    document.addEventListener('keydown', onKey, true);

    // 点遮罩空白 = 取消（点面板本体不冒泡到此处目标判断）
    backdrop.addEventListener('pointerdown', (ev) => {
      if (ev.target === backdrop) done(null);
    });
    if (input) {
      input.addEventListener('keydown', (ev) => {
        if (ev.key === 'Enter' && input.value) {
          ev.preventDefault();
          // Enter = 按下第一个（默认）动作
          done({ value: actions.length ? actions[0].value : 'ok', password: input.value, text: input.value });
        }
      });
    }

    document.body.appendChild(backdrop);
    (input || modal.querySelector('button')).focus();
  });
}

/**
 * 电源二次密码确认。确认 → {password}；取消/Esc → null。
 * 取消时调用方必须保证一个请求都不发（验收 F4）。
 */
export function askPassword(title, body) {
  return askModal({
    title,
    body: body || '此操作需要再次输入当前账户密码。',
    withPassword: true,
    actions: [
      { label: '确认', value: 'ok', kind: 'danger' },
      { label: '取消', value: null },
    ],
  });
}

/** 是/否确认（无密码）。resolve(true) / null。 */
export function askConfirm(title, body, danger = true) {
  return askModal({
    title,
    body,
    actions: [
      { label: '确定', value: 'ok', kind: danger ? 'danger' : '' },
      { label: '取消', value: null },
    ],
  }).then((v) => v !== null);
}
