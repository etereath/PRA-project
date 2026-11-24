// Public @oai/sky composition. Import inside node_repl after its skill setup.
// No internal helper protocol, SDK fallback, generic click endpoint or logger.
import { spawn } from 'node:child_process';
import { resolve } from 'node:path';
import { createHash } from 'node:crypto';

const fail = code => { throw new Error(code); };
const textNode = line => line.match(/^(\s*)(\d+) (\S+) (.*)$/u);
const hostEnvironment = typeof process === 'undefined' ? {} : process.env;

export function activeNodes(tree) {
  const lines = String(tree).split('\nDocument text:')[0].split('\n');
  const frames = lines.map((line, i) => /\d+ 文档 Page-Frame /u.test(line) ? i : -1).filter(i => i >= 0);
  if (!frames.length) fail('SKY_ACTIVE_PAGE_MISSING');
  const start = frames.at(-1), depth = textNode(lines[start])?.[1].length;
  if (depth == null) fail('SKY_ACTIVE_PAGE_MISSING');
  const end = lines.findIndex((line, i) => i > start && textNode(line)?.[1].length <= depth);
  return lines.slice(start + 1, end < 0 ? undefined : end).map(textNode).filter(Boolean)
    .map(m => ({ index: Number(m[2]), kind: m[3], name: m[4] }));
}

export function supplyParentContext(tree, target, observedAt) {
  // The native supplier list retains its parent in the same fresh UIA state.
  // Read that parent again; navigation-time totals can lag the child rendering.
  const lines = String(tree).split('\nDocument text:')[0].split('\n');
  const frames = lines.map((line, i) => /\d+ 文档 Page-Frame /u.test(line) ? i : -1).filter(i => i >= 0);
  const candidates = frames.map((start, index) => lines.slice(start + 1, frames[index + 1] ?? lines.length)
    .map(textNode).filter(m => m && m[3] === '文本').map(m => m[4]))
    .filter(texts => texts.includes('销售量(扎)') && texts.includes('商品列表'));
  if (candidates.length !== 1) fail('SKY_SUPPLY_SUMMARY_UNAVAILABLE');
  const texts = candidates[0], dates = texts.filter(value => /^20\d\d-\d\d-\d\d$/u.test(value));
  if (dates.length !== 1 || dates[0] !== target) fail('SKY_SELECTED_DATE_MISMATCH');
  const quantityIndex = texts.indexOf('销售量(扎)');
  if (texts.filter(value => value === '销售量(扎)').length !== 1 || !/^[0-9]+$/u.test(texts[quantityIndex + 1] || '')) {
    fail('SKY_SUPPLY_SUMMARY_UNAVAILABLE');
  }
  const bound = { selected_date: target, total_quantity: texts[quantityIndex + 1], unit: '扎' };
  return { ...bound, page: 'today', layout: 'mayi-native-supply-v1', observed_at: observedAt,
    parent_content_sha256: createHash('sha256').update(JSON.stringify(bound), 'utf8').digest('hex') };
}

export function createMayiSkyPort(sky, { credentials = null } = {}) {
  let window, state, loginAttempted = false, deadline = Infinity, sourceContext = null;
  const fresh = async ({ inputGeometry = false } = {}) => {
    if (Date.now() >= deadline) fail('SKY_OPERATION_EXPIRED');
    const all = await sky.list_windows();
    if (all.some(w => String(w.app).includes('LockApp.exe'))) fail('SKY_DESKTOP_LOCKED');
    const windows = all.filter(w => w.title === '蚂蚁花团供应商');
    if (windows.length !== 1) fail('SKY_TARGET_WINDOW_UNAVAILABLE');
    window = windows[0];
    // UIA text alone does not supply geometry for Sky's coordinate fallback.
    // Bring the target forward before capturing: an occluded capture can show
    // another app even while the target's accessibility tree remains readable.
    if (inputGeometry) await sky.activate_window({ window });
    state = await sky.get_window_state({ window, include_screenshot: inputGeometry, include_text: true });
    window = state.window;
    if (!state.accessibility?.tree) fail('SKY_UIA_UNAVAILABLE');
    return activeNodes(state.accessibility.tree);
  };
  const one = (nodes, name) => {
    const found = nodes.filter(n => n.name === name);
    if (found.length !== 1) fail('SKY_ACTION_SCOPE_AMBIGUOUS');
    return found[0];
  };
  const clickObserved = async (index, { inputGeometry = true } = {}) => {
    if (Date.now() >= deadline) fail('SKY_OPERATION_EXPIRED');
    const observation = state;
    const screenshotId = observation?.screenshots?.[0]?.id;
    if (inputGeometry && !screenshotId) fail('SKY_INPUT_GEOMETRY_UNAVAILABLE');
    state = null;
    await sky.click({ window: observation.window, element_index: index,
      ...(inputGeometry ? { screenshotId } : {}) });
    await fresh();
  };
  const click = async (name, options = {}) => {
    const nodes = await fresh({ inputGeometry: options.inputGeometry !== false });
    await clickObserved(one(nodes, name).index, options);
  };
  const isHome = nodes => nodes.some(n => n.name === '今日供应') && nodes.some(n => n.name === '明日备货');
  const settled = async (predicate, code) => {
    const until = Math.min(deadline, Date.now() + 5000);
    while (Date.now() < until) {
      const nodes = await fresh();
      if (predicate(nodes, state.accessibility.tree)) return nodes;
      await new Promise(resolveWait => setTimeout(resolveWait, 200));
    }
    fail(code);
  };
  const emptySearch = (nodes, label) => {
    const edits = nodes.filter(n => n.kind === '编辑');
    if (edits.length === 1) return edits[0].name === label || edits[0].name === label + ' Value:';
    if (edits.length !== 2) return false;
    const wrapper = edits.find(n => n.name === '(settable, string) Value: ' + label);
    if (!wrapper) return false;
    const lines = state.accessibility.tree.split('\nDocument text:')[0].split('\n');
    const start = lines.findIndex(line => Number(textNode(line)?.[2]) === wrapper.index);
    if (start < 0) return false;
    const depth = textNode(lines[start])[1].length;
    const end = lines.findIndex((line, i) => i > start && textNode(line)?.[1].length <= depth);
    const nested = lines.slice(start + 1, end < 0 ? undefined : end).map(textNode).filter(Boolean)
      .filter(m => m[3] === '编辑');
    return nested.length === 1 && nested[0][4] === '(settable, string)';
  };
  const login = async () => {
    let nodes = await fresh();
    // The authenticated homepage also repeats the welcome text in its notice.
    if (isHome(nodes)) {
      return;
    }
    if (!nodes.some(n => /^欢迎使用蚂蚁花团供应商(?:员工)?端$/u.test(n.name))) {
      return;
    }
    if (loginAttempted || !credentials) fail('SKY_LOGIN_REQUIRED');
    loginAttempted = true;
    if (!nodes.some(n => n.name === '欢迎使用蚂蚁花团供应商员工端')) {
      const employee = nodes.filter(n => n.name === '员工' || n.name === '员工登录');
      if (employee.length !== 1) fail('SKY_EMPLOYEE_LOGIN_UNAVAILABLE');
      await click(employee[0].name);
      nodes = await settled(n => n.some(item => item.name === '欢迎使用蚂蚁花团供应商员工端'), 'SKY_EMPLOYEE_LOGIN_NOT_CONFIRMED');
    }
    const inputField = (items, label) => {
      const fields = items.filter(n => /编辑|输入/u.test(n.kind) && n.name.endsWith('Value: ' + label));
      if (fields.length !== 1) fail('SKY_LOGIN_INPUT_SCOPE_AMBIGUOUS');
      // WeChat exposes a placeholder wrapper and one real nested edit. Setting
      // the wrapper can report success while leaving the actual field empty.
      const lines = state.accessibility.tree.split('\nDocument text:')[0].split('\n');
      const start = lines.findIndex(line => Number(textNode(line)?.[2]) === fields[0].index);
      if (start < 0) fail('SKY_LOGIN_INPUT_SCOPE_AMBIGUOUS');
      const depth = textNode(lines[start])[1].length;
      const end = lines.findIndex((line, i) => i > start && textNode(line)?.[1].length <= depth);
      const edits = lines.slice(start + 1, end < 0 ? undefined : end).map(textNode).filter(Boolean)
        .filter(m => m[3] === '编辑' && m[4] === '(settable, string)');
      if (edits.length !== 1) fail('SKY_LOGIN_INPUT_SCOPE_AMBIGUOUS');
      return { index: Number(edits[0][2]) };
    };
    for (const label of ['请输入您的账号', '请输入您的密码']) inputField(nodes, label);
    const secret = await credentials();
    try {
      for (const [label, value] of [['请输入您的账号', secret.account], ['请输入您的密码', secret.password]]) {
        nodes = await fresh();
        const field = inputField(nodes, label);
        await sky.set_value({ window, element_index: field.index, value });
        // Rendering is asynchronous and the password is deliberately masked.
        // Account equality is checked privately; authentication confirms the
        // password after the sole submission, never by printing its value.
        await settled(items => items.some(n => n.kind === '编辑' &&
          (n.name.endsWith('Value: ' + value) ||
           (label === '请输入您的密码' && /Value: [*•●]+$/u.test(n.name)))),
        'SKY_LOGIN_INPUT_NOT_CONFIRMED');
      }
      // Keep filled fields out of screenshot output. This port permits at most
      // one login attempt, including after a successfully recovered expiry.
      await click('登录', { inputGeometry: false });
      nodes = await settled(isHome, 'SKY_LOGIN_NOT_CONFIRMED');
      if (nodes.some(n => /验证码|认证|登录失败/u.test(n.name))) fail('SKY_LOGIN_MANUAL_INTERVENTION');
    } finally {
      secret.account = ''; secret.password = '';
    }
  };
  const home = async () => {
    await login();
    for (let i = 0; i < 4; i++) {
      let nodes = await fresh();
      if (isHome(nodes)) return;
      nodes = await fresh({ inputGeometry: true });
      const homeTabs = nodes.filter(n => n.name === '首页');
      if (homeTabs.length === 1) {
        await clickObserved(homeTabs[0].index);
        await settled(isHome, 'SKY_HOME_NAVIGATION_NOT_CONFIRMED');
        return;
      }
      // Known observed native return glyph, never a retained background footer.
      let back = nodes.filter(n => n.name === '返回' || n.name === '\ue668');
      let nativeSupplyReturn = false;
      if (!back.length) {
        const lines = state.accessibility.tree.split('\nDocument text:')[0].split('\n');
        const frames = lines.map((line, i) => /\d+ 文档 Page-Frame /u.test(line) ? i : -1).filter(i => i >= 0);
        const title = frames.at(-1) - 1;
        const group = lines[title - 2]?.match(/^(\s*)\d+ 组$/u);
        const graphic = lines[title - 1]?.match(/^(\s*)(\d+) 图形$/u);
        if (/文本 (?:供应列表|明日备货)$/u.test(lines[title] || '') && title >= 2 && group && graphic && graphic[1].length > group[1].length) {
          back = [{ index: Number(graphic[2]) }];
          nativeSupplyReturn = /文本 供应列表$/u.test(lines[title]) &&
            nodes.filter(n => n.kind === '文本').slice(0, 3).map(n => n.name).join('|') === '花材信息|合计|待入位';
        }
      }
      if (back.length !== 1) fail('SKY_HOME_NAVIGATION_UNSUPPORTED');
      const framesBefore = (state.accessibility.tree.match(/\d+ 文档 Page-Frame /gu) || []).length;
      if (nativeSupplyReturn) {
        // This native graphic reports a successful indexed click without
        // navigating. The observed 562x1054 layout has its return at (30,56).
        // Bind that point to this fresh target capture; other geometry fails.
        const observation = state, screenshot = observation.screenshots?.[0];
        if (!screenshot?.id || screenshot.width !== 562 || screenshot.height !== 1054) fail('SKY_INPUT_GEOMETRY_UNAVAILABLE');
        state = null;
        await sky.click({ window: observation.window, screenshotId: screenshot.id, x: 30, y: 56 });
        await fresh();
      } else {
        await clickObserved(back[0].index);
      }
      await settled((items, tree) => isHome(items) || (tree.match(/\d+ 文档 Page-Frame /gu) || []).length < framesBefore,
        'SKY_RETURN_NAVIGATION_NOT_CONFIRMED');
    }
    fail('SKY_HOME_NAVIGATION_NOT_CONFIRMED');
  };
  const selectDate = async target => {
    if (!/^20\d\d-\d\d-\d\d$/u.test(target)) fail('SKY_DATE_INVALID');
    const nodes = await fresh({ inputGeometry: true });
    const dates = nodes.filter(n => /^20\d\d-\d\d-\d\d$/u.test(n.name));
    if (dates.length !== 1) fail('SKY_DATE_SCOPE_AMBIGUOUS');
    await clickObserved(dates[0].index);
    await settled((_, tree) => /文本 选择器\s*$/mu.test(tree), 'SKY_NATIVE_PICKER_UNAVAILABLE');
    // Native picker is outside the retained Page-Frame. Only picker subtree
    // nodes are eligible; a missing visible column value fails explicitly.
    for (const name of [Number(target.slice(0, 4)) + '年', Number(target.slice(5, 7)) + '月', Number(target.slice(8, 10)) + '日']) {
      await fresh({ inputGeometry: true });
      const lines = state.accessibility.tree.split('\nDocument text:')[0].split('\n');
      const picker = lines.findIndex(line => /文本 选择器$/u.test(line));
      if (picker < 0) fail('SKY_NATIVE_PICKER_UNAVAILABLE');
      const depth = textNode(lines[picker])[1].length;
      const end = lines.findIndex((line, i) => i > picker && textNode(line)?.[1].length < depth);
      const candidates = lines.slice(picker + 1, end < 0 ? undefined : end).map(textNode).filter(Boolean)
        .filter(m => m[4] === name);
      if (candidates.length !== 1) fail('SKY_DATE_COLUMN_UNAVAILABLE');
      await clickObserved(Number(candidates[0][2]));
    }
    // Confirmation is restricted to the observed native picker region.
    await fresh({ inputGeometry: true });
    const finalLines = state.accessibility.tree.split('\nDocument text:')[0].split('\n');
    const pickerStart = finalLines.findIndex(line => /文本 选择器$/u.test(line));
    if (pickerStart < 0) fail('SKY_NATIVE_PICKER_UNAVAILABLE');
    const pickerDepth = textNode(finalLines[pickerStart])[1].length;
    const pickerEnd = finalLines.findIndex((line, i) => i > pickerStart && textNode(line)?.[1].length < pickerDepth);
    const confirm = finalLines.slice(pickerStart + 1, pickerEnd < 0 ? undefined : pickerEnd)
      .map(textNode).filter(Boolean).filter(m => m[4] === '确认' || m[4] === '确定');
    if (confirm.length !== 1) fail('SKY_DATE_CONFIRM_UNAVAILABLE');
    await clickObserved(Number(confirm[0][2]));
    await settled((items, tree) => !/文本 选择器\s*$/mu.test(tree) && items.some(n => n.name === target), 'SKY_SELECTED_DATE_MISMATCH');
  };
  const observe = async () => {
    await fresh();
    return { tree: state.accessibility.tree, observed_at: new Date().toISOString() };
  };
  const observeList = async () => {
    const view = await observe();
    if (sourceContext?.page === 'today') {
      sourceContext = supplyParentContext(view.tree, sourceContext.selected_date, view.observed_at);
    }
    return { ...view, source_context: sourceContext };
  };
  const scroll = async ({ toStart = false } = {}) => {
    const nodes = await fresh({ inputGeometry: true });
    const panes = nodes.filter(n => /窗格|列表/u.test(n.kind) && /商品|订单|备货/u.test(n.name));
    if (panes.length === 1) {
      await sky.perform_secondary_action({ window, element_index: panes[0].index, action: toStart ? 'Scroll Up' : 'Scroll Down' });
    } else {
      const text = nodes.filter(n => n.kind === '文本').map(n => n.name);
      const recognized = (sourceContext?.page === 'today' && text.slice(0, 3).join('|') === '花材信息|合计|待入位') ||
        (['online', 'waiting'].includes(sourceContext?.page) && text.includes('商品名称搜索') && text.includes('上架中') && text.includes('待上架')) ||
        (sourceContext?.page === 'orders' && text.includes('选择日期') && text.includes(sourceContext.selected_date) && text.includes('订单号搜索')) ||
        (sourceContext?.page === 'frozen' && text.slice(0, 3).join('|') === '商品名称|汇总数量|金额');
      if (!recognized) fail('SKY_LIST_SCROLL_SCOPE_UNAVAILABLE');
      const screenshot = state.screenshots[0];
      if (!screenshot?.id || !(screenshot.width >= 360 && screenshot.height >= 600)) fail('SKY_INPUT_GEOMETRY_UNAVAILABLE');
      // Calibrated to the observed list area between the fixed header/footer.
      // A short wheel step preserves overlap for the existing Python Reader.
      await sky.scroll({ window, screenshotId: screenshot.id, x: Math.round(screenshot.width / 2),
        y: Math.round(screenshot.height * 0.6), scrollX: 0,
        scrollY: toStart ? -Math.round(screenshot.height * 3) : Math.min(320, Math.round(screenshot.height * 0.3)) });
    }
    await fresh();
  };
  const resetOrderStart = async () => {
    // WeChat retains the tab's scroll position, including after selecting the
    // same date. Reset before the Python scan; its total/overlap guards remain.
    let previous = null;
    for (let i = 0; i < 20; i++) {
      await scroll({ toStart: true });
      await new Promise(resolveWait => setTimeout(resolveWait, 300));
      const nodes = await fresh();
      const texts = nodes.filter(n => n.kind === '文本').map(n => n.name);
      const signature = JSON.stringify(texts);
      const ready = texts.some(text => /^单号：[0-9]+$/u.test(text)) || texts.includes('暂无订单');
      if (ready && signature === previous) return;
      previous = signature;
    }
    fail('SKY_ORDER_START_NOT_CONFIRMED');
  };
  const operations = {
    open_home_read_only: home,
    open_frozen_sales_read_only: async () => {
      sourceContext = null;
      await home(); await click('明日备货');
      sourceContext = { page: 'frozen' };
    },
    open_today_supply_read_only: async ({ target }) => {
      sourceContext = null;
      await home(); await click('今日供应');
      await settled(nodes => nodes.some(n => /^20\d\d-\d\d-\d\d$/u.test(n.name)) && nodes.some(n => n.name === '商品列表'), 'SKY_TODAY_SUPPLY_NOT_CONFIRMED');
      await selectDate(target);
      await fresh();
      sourceContext = supplyParentContext(state.accessibility.tree, target, new Date().toISOString());
      await click('商品列表');
      await settled(nodes => nodes.filter(n => n.kind === '文本').slice(0, 3).map(n => n.name).join('|') === '花材信息|合计|待入位',
        'SKY_SUPPLY_LIST_NOT_CONFIRMED');
    },
    open_order_date_read_only: async ({ target }) => {
      sourceContext = null;
      await home(); await click('订单管理');
      await settled(nodes => nodes.some(n => n.name === '选择日期') && nodes.some(n => /^20\d\d-\d\d-\d\d$/u.test(n.name)),
        'SKY_ORDER_PAGE_NOT_CONFIRMED');
      await selectDate(target);
      const nodes = await fresh();
      if (!emptySearch(nodes, '订单号搜索')) fail('SKY_ORDER_SEARCH_NOT_EMPTY');
      sourceContext = { page: 'orders', selected_date: target };
      await resetOrderStart();
    },
    open_listing_page_read_only: async ({ page }) => {
      sourceContext = null;
      if (!['online', 'waiting'].includes(page)) fail('SKY_LIST_SCOPE_INVALID');
      await home(); await click('商品管理');
      await settled(nodes => nodes.some(n => n.name === '上架中') && nodes.some(n => n.name === '待上架'), 'SKY_LISTING_PAGE_NOT_CONFIRMED');
      await click(page === 'online' ? '上架中' : '待上架');
      const nodes = await settled(items => {
        const text = items.filter(n => n.kind === '文本').map(n => n.name);
        return !text.some(value => value.startsWith('加载中')) &&
          (text.includes(page === 'online' ? '下架' : '上架') || text.includes('暂无信息') || text.includes('暂无数据'));
      }, 'SKY_LISTING_SCOPE_NOT_CONFIRMED');
      if (!emptySearch(nodes, '商品名称搜索')) fail('SKY_LISTING_SEARCH_NOT_EMPTY');
      sourceContext = { page, layout: 'mayi-native-listing-v1', search_empty: true, observed_at: new Date().toISOString() };
    },
    observe_order_page: observe, observe_home_page: observe,
    observe_frozen_sales_page: observe, observe_today_supply_page: observeList, observe_listing_page: observeList,
    scroll_orders_read_only: () => scroll(), scroll_frozen_sales_read_only: () => scroll(),
    scroll_today_supply_read_only: () => scroll(), scroll_listing_read_only: () => scroll(),
  };
  return {
    async execute(request) {
      if (!Object.hasOwn(operations, request.operation)) fail('SKY_OPERATION_NOT_ALLOWED');
      deadline = Date.parse(request.expires_at);
      if (!Number.isFinite(deadline) || Date.now() >= deadline) fail('SKY_OPERATION_EXPIRED');
      try { return await operations[request.operation](request.parameters || {}); }
      finally { state = null; }
    },
  };
}

export function credentialLoader({ python, workspace, configPath }) {
  return () => new Promise((accept, reject) => {
    const child = spawn(python, [resolve(workspace, 'scripts/read_uia_login_credential.py'), configPath], {
      cwd: workspace, windowsHide: true, stdio: ['ignore', 'pipe', 'ignore'],
      env: { ...hostEnvironment, PYTHONIOENCODING: 'utf-8', PRA_UIA_CREDENTIAL_MEMORY_PIPE: '1' },
    });
    let privateOutput = '';
    child.stdout.setEncoding('utf8');
    child.stdout.on('data', data => { privateOutput += data; if (privateOutput.length > 16384) child.kill(); });
    child.on('error', () => reject(new Error('SKY_CREDENTIAL_UNAVAILABLE')));
    child.on('exit', code => {
      try { if (code !== 0) fail('SKY_CREDENTIAL_UNAVAILABLE'); accept(JSON.parse(privateOutput)); }
      catch { reject(new Error('SKY_CREDENTIAL_UNAVAILABLE')); }
      finally { privateOutput = ''; }
    });
  });
}

export function startReadOnlyHost({ sky, python, workspace, runtimeDb, heartbeat, products, platformMappings, locator, credentialConfigPath, accountId = '', once = true, closing = true }) {
  // Caller supplies a NEW isolated Runtime. This is an existing host process,
  // not another cadence scheduler. node_repl must remain available to Sky.
  // Await completion inside the active node_repl call: detached callbacks do
  // not establish a supported background Computer Use execution context.
  if (once !== true) fail('SKY_BACKGROUND_RUNTIME_UNAVAILABLE');
  if (resolve(runtimeDb).toLowerCase().startsWith(resolve(workspace).toLowerCase() + '\\')) fail('SKY_RUNTIME_MUST_BE_OUTSIDE_GIT');
  const credentials = credentialConfigPath ? credentialLoader({ python, workspace, configPath: credentialConfigPath }) : null;
  const port = createMayiSkyPort(sky, { credentials });
  const args = ['-m', 'scripts.run_automation_service', '--windows-uia-read-only', '--sky-stdio-read-only', '--enable-uia-listing-read-only',
    '--runtime-db', runtimeDb, '--heartbeat', heartbeat, '--products', products, '--platform-mappings', platformMappings, '--listing-locator', locator];
  // Compatibility input for the existing single controlled account; the host
  // cannot consume Runtime Product/Mapping authority without its configuration.
  if (accountId) args.push('--account-id', accountId);
  if (once) args.push('--once');
  const child = spawn(python, args, { cwd: workspace, windowsHide: true, stdio: ['pipe', 'pipe', 'ignore'],
    env: { ...hostEnvironment, PYTHONIOENCODING: 'utf-8', PRA_CURRENT_SALES_CADENCE_SECONDS: '600', PRA_ENABLE_DAILY_CLOSING: closing ? '1' : '0' } });
  let pending = '', chain = Promise.resolve(), requestCount = 0, failedCount = 0, stopping = false;
  const failureCodes = [];
  child.stdout.setEncoding('utf8');
  child.stdout.on('data', data => {
    pending += data;
    if (pending.length > 2_100_000) { child.kill(); return; }
    let newline;
    while ((newline = pending.indexOf('\n')) >= 0) {
      const line = pending.slice(0, newline); pending = pending.slice(newline + 1);
      if (!line.startsWith('PRA_SKY_REQUEST ')) continue;
      chain = chain.then(async () => {
        if (stopping) return;
        let request;
        try {
          request = JSON.parse(line.slice('PRA_SKY_REQUEST '.length)); requestCount++;
          const value = await port.execute(request);
          if (child.stdin.writable) child.stdin.write(JSON.stringify({ id: request.id, ok: true, value }) + '\n', 'utf8');
        } catch (error) {
          failedCount++;
          const errorCode = /^SKY_[A-Z_]+$/u.test(String(error.message)) ? error.message : 'SKY_READ_ONLY_OPERATION_FAILED';
          if (failureCodes.length < 8) failureCodes.push(errorCode);
          if (request && child.stdin.writable) child.stdin.write(JSON.stringify({ id: request.id, ok: false, error_code: errorCode }) + '\n', 'utf8');
        }
      });
    }
  });
  return { child, summary: () => ({ requestCount, failedCount, failureCodes: [...failureCodes], running: child.exitCode === null }),
    completion: new Promise(resolveResult => {
      const finish = code => {
        stopping = true;
        // Await the in-flight public Sky operation before releasing the caller.
        const complete = () => resolveResult({ code, requestCount, failedCount, failureCodes: [...failureCodes] });
        chain.then(complete, complete);
      };
      child.on('error', () => finish(2));
      child.on('exit', finish);
    }),
    stop: () => { stopping = true; return child.kill(); } };
}
