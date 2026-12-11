import { t as tr } from './i18n/core.js';
import { html, useEffect, useState } from './i18n/ui.js';

const ENDPOINT = '/api/controller-mode';
const choices = () => ({ original: tr('原有手柄'), wii: 'Wii Remote' });

export function ControllerMode({ api, onActive }) {
  const [state, setState] = useState(null);
  const [choice, setChoice] = useState('');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');

  const read = (next) => {
    setState(next);
    setChoice(next.pending || next.active);
    onActive?.(next.active);
  };
  useEffect(() => {
    let active = true;
    api(ENDPOINT).then((response) => {
      if (!active) return;
      if (response.ok) read(response.data);
      else setError(response.error || tr('暂时无法读取或保存手柄类型。'));
    }).catch(() => {
      if (active) setError(tr('暂时无法读取或保存手柄类型。'));
    });
    return () => { active = false; };
  }, [api, onActive]);

  const save = async (event) => {
    event.preventDefault();
    if (saving || !state?.available || choice === (state.pending || state.active)) return;
    setSaving(true);
    setError('');
    try {
      const response = await api(ENDPOINT, { mode: choice });
      if (response.ok) read(response.data);
      else setError(response.error || tr('暂时无法读取或保存手柄类型。'));
    } catch {
      setError(tr('暂时无法读取或保存手柄类型。'));
    } finally {
      setSaving(false);
    }
  };

  const labels = choices();
  return html`<section class="controller-mode">
    <h3>手柄类型</h3>
    ${state ? html`<p>${tr`当前使用：${labels[state.active]}`}</p>` : null}
    ${state?.available === false ? html`<p>此镜像未安装支持网页切换的 Wii 适配器。</p>` : null}
    ${state?.available ? html`<form onSubmit=${save}>
      <label>下次启动时使用
        <select value=${choice} disabled=${saving}
          onChange=${(event) => setChoice(event.currentTarget.value)}>
          ${Object.entries(labels).map(([mode, label]) => html`<option value=${mode}>${label}</option>`)}
        </select>
      </label>
      <button class="btn-light" type="submit"
        disabled=${saving || choice === (state.pending || state.active)}>保存选择</button>
    </form>` : null}
    ${state?.pending ? html`<p role="status">${tr`已选择 ${labels[state.pending]}，重启鸭子后生效。`}</p>` : null}
    ${state?.apply_failed ? html`<p role="alert">上次启动时未能切换手柄。请断开其他手柄后重试。</p>` : null}
    ${error ? html`<p role="alert">${tr(error)}</p>` : null}
  </section>`;
}
