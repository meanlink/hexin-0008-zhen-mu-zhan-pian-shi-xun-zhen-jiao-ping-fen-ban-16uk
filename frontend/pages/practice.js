import {needle} from '../needle-api.js';
import {options, slips} from '../needle-state.js';
import {action} from '../needle-form.js';
import {can, esc, flash, tag} from '../ui.js';

function verification(slip, felts) {
  const compatible = felts.filter(felt => felt.code !== slip.felt_code && felt.cohort === 'exercise' && felt.pattern === slip.pattern);
  if (!compatible.length) return '<p class="empty">先登记另一块同线型复练毡。</p>';
  return `<form data-felt="${esc(slip.felt_code)}" data-ordinal="${esc(slip.ordinal)}" class="verify-line">
    <label>复练毡<select name="followup_felt">${options(compatible)}</select></label>
    <label>复练针号<input type="number" name="followup_ordinal" min="1" max="100" value="1" required></label>
    <button type="submit">核销复练签</button><p role="status" data-status hidden></p></form>`;
}

function provenance(row) {
  if (row.state !== 'verified') return '';
  const moved = row.original_followup_felt && (
    row.original_followup_felt !== row.followup_felt || row.original_followup_ordinal !== row.followup_ordinal);
  return `<p>复练证据 ${esc(row.followup_felt)} / 针 ${esc(row.followup_ordinal)}` +
    (moved ? ` · 原核销 ${esc(row.original_followup_felt)} / 针 ${esc(row.original_followup_ordinal)}` : '') +
    `</p><p><button type="button" data-history data-felt="${esc(row.felt_code)}" data-ordinal="${esc(row.ordinal)}">核销记录</button></p>
    <ol class="history" data-history-out hidden></ol>`;
}

function swapPanel(verified) {
  if (verified.length < 2) return '<p class="empty">至少两张已核销复练签才能换针。</p>';
  const choices = verified.map(row => `<option value="${esc(row.felt_code)}|${esc(row.ordinal)}">
    ${esc(row.felt_code)} / 针 ${esc(row.ordinal)} → ${esc(row.followup_felt)} / 针 ${esc(row.followup_ordinal)}</option>`).join('');
  return `<form id="swap-slips" class="swap-line">
    <label>第一张复练签<select name="first">${choices}</select></label>
    <label>第二张复练签<select name="second">${choices}</select></label>
    <button type="submit">互换复练针</button><p role="status" data-status hidden></p></form>`;
}

function eventLine(row) {
  const when = row.occurred_at ? String(row.occurred_at).replace('T', ' ').slice(0, 19) : '';
  return `<li>${esc(when)} · ${esc(row.source === 'swap' ? '换针' : '首次核销')} → ${esc(row.followup_felt)} / 针 ${esc(row.followup_ordinal)}
    （${esc(row.actor)}）</li>`;
}

export async function practice(root) {
  const felts = await needle.felts();
  root.innerHTML = `<h2>教学复练台</h2><p>授课时按复练签补测另一片同线型练习毡，再核销原记录。核销错针时可两两换回。</p>
    <p data-status role="status" hidden></p><div id="slip-tray"></div>
    <section id="swap-tray"><h3>换针更正</h3><div id="swap-body"></div></section>`;
  const tray = root.querySelector('#slip-tray');
  const swapBody = root.querySelector('#swap-body');
  // One key per intended swap: retries of the same pair reuse it, a different pair gets a
  // fresh one. http.js only sets `status` when a reply arrived, so a network failure keeps it.
  let pendingSwap = null;

  async function load() {
    const rows = await needle.slips();
    tray.innerHTML = rows.map(row => `<article class="practice-slip">
      <header><strong>${esc(row.felt_code)} / 针 ${esc(row.ordinal)}</strong>${tag(slips[row.state], row.state)}</header>
      <h3>${esc(row.assignment)}</h3><p>${esc(row.lesson)} · 签发分数 ${row.score.toFixed(4)}</p>
      ${row.state === 'verified' ? provenance(row) :
        (can('admin') ? verification(row, felts) : '')}</article>`).join('') ||
      '<p class="empty">边界回看页签发的复练签会出现在这里。</p>';
    tray.querySelectorAll('form').forEach(form => action(form, async body => {
      const result = await needle.verify(form.dataset.felt, form.dataset.ordinal, body);
      await load();
      flash(root, result.felt_code + ' 已核销');
    }));
    tray.querySelectorAll('[data-history]').forEach(button => {
      button.onclick = async () => {
        const events = await needle.history(button.dataset.felt, button.dataset.ordinal);
        const out = button.closest('article').querySelector('[data-history-out]');
        out.innerHTML = events.map(eventLine).join('') || '<li>暂无记录</li>';
        out.hidden = false;
      };
    });
    const verified = rows.filter(row => row.state === 'verified');
    swapBody.innerHTML = can('admin') ? swapPanel(verified) : '<p class="empty">只有负责人可以换针。</p>';
    const form = swapBody.querySelector('#swap-slips');
    action(form, async body => {
      const [first, second] = [body.first, body.second].map(value => {
        const [felt_code, ordinal] = value.split('|');
        const row = verified.find(item => item.felt_code === felt_code && Number(item.ordinal) === Number(ordinal));
        return {felt_code, ordinal: Number(ordinal), expected_followup_felt: row.followup_felt,
          expected_followup_ordinal: Number(row.followup_ordinal)};
      });
      if (first.felt_code === second.felt_code && first.ordinal === second.ordinal) {
        throw new Error('请选择两张不同的复练签');
      }
      const signature = [first, second].map(leg => leg.felt_code + '#' + leg.ordinal).sort().join('|');
      if (!pendingSwap || pendingSwap.signature !== signature) {
        pendingSwap = {signature, key: crypto.randomUUID ? crypto.randomUUID()
          : String(Date.now()) + Math.random().toString(16).slice(2)};
      }
      try {
        const result = await needle.swap({request_key: pendingSwap.key, slips: [first, second]});
        pendingSwap = null;
        await load();
        flash(root, '已互换 ' + result.slips.map(row => row.felt_code + ' 针 ' + row.ordinal).join(' 与 '));
      } catch (error) {
        // A definite 4xx refusal is final; keep the key only when the receipt is uncertain
        // (network failure or 5xx) so a retry replays instead of swapping twice.
        if (error.status && error.status < 500) pendingSwap = null;
        throw error;
      }
    });
  }
  await load();
}
