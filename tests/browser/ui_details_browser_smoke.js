async (page) => {
  const base = 'http://127.0.0.1:8768/src/intext/assets/';
  const check = (pass, name) => { if (!pass) throw new Error(name); };
  const focus = () => page.evaluate(() => document.activeElement.id);
  const warning = page.locator('#action-warning');
  const live = page.locator('#announcement');
  const copyIcon = page.locator('#copy .copy-warning');
  const modelName = page.locator('#model .model-name');
  const centeredReadingFocus = selector => page.locator('#panel').evaluate((panel, selector) => {
    const line = panel.querySelector(selector);
    const range = document.createRange();
    range.selectNodeContents(line);
    const text = range.getClientRects()[0];
    const mark = getComputedStyle(panel, '::after');
    const offset = new DOMMatrixReadOnly(mark.transform).m42;
    const center = panel.getBoundingClientRect().top + parseFloat(mark.top) + offset + parseFloat(mark.height) / 2;
    return getComputedStyle(panel).outlineStyle === 'none' && mark.width === '2px' && mark.height === '12px' &&
      mark.backgroundImage === 'none' && Math.abs(center - (text.top + text.height / 2 + 1)) < 0.5;
  }, selector);
  const checkCopyFailure = async (name, before) => {
    await copyIcon.waitFor({state:'visible'});
    const after = await modelName.boundingBox();
    check(await warning.isHidden() && await live.textContent() === '复制失败，请重试' &&
      await page.locator('#copy').getAttribute('data-tooltip') === '复制失败，请重试', 'copy failure stays on the button');
    check(await modelName.textContent() === name && before && after &&
      Object.keys(before).every(key => Math.abs(before[key] - after[key]) < 0.5), 'copy failure leaves the model caption in place');
  };
  const load = async (file, width, height) => {
    await page.setViewportSize({width,height});
    await page.goto(base + file + '.html');
  };
  for (const colorScheme of ['light', 'dark']) {
    await page.emulateMedia({colorScheme, reducedMotion:'reduce', forcedColors:'none'});
    await load('popup',460,312);
    const raw = '- one\n- two\n\n[Guide](https://example.invalid/) and `code`';
    await page.evaluate(source => {
      window.copied = '';
      window.pywebview = {api:{copy_text:async text => { window.copied = text; return false; },submit_text:async () => false}};
      window.popupState = {seq:1,source,from:'英语',to:'简体中文',sourceLang:'en',resultLang:'zh', model:'long-model-'.repeat(15)};
      intext.apply({...window.popupState,status:'正在翻译'});
      intext.apply({...window.popupState,result:'[参考资料](https://example.invalid/)'});
    },raw);
    check(await live.textContent() === '翻译完成', 'popup announces completion');
    check(await page.locator('#result').innerText() === '参考资料' &&
      await page.locator('#result a, #result .md-link').count() === 0, 'suppressed link is ordinary text');
    check(await page.locator('#model svg').isVisible() &&
      (await page.locator('#model').getAttribute('aria-label')).startsWith('请求设置：long-model'), 'settings glyph survives ellipsis');
    const modelStyle = () => page.evaluate(() => {
      const model = document.getElementById('model');
      const glyph = model.querySelector('svg');
      const style = getComputedStyle(glyph);
      const actualStroke = parseFloat(style.strokeWidth) * glyph.clientWidth / glyph.viewBox.baseVal.width;
      return glyph.clientWidth === 14 && glyph.clientHeight === 14 && model.offsetHeight >= 24 &&
        actualStroke > 1.1 && actualStroke < 1.3 && style.stroke === getComputedStyle(model).color &&
        getComputedStyle(model).fontSize === '13px';
    });
    check(await modelStyle(), 'model settings uses a compact glyph balanced with the caption');
    const popupCaption = await modelName.boundingBox();
    await page.keyboard.press('Tab');
    await page.locator('#content').focus();
    check(await centeredReadingFocus('#result p'), 'reading focus centers on the first line without a frame');
    await page.evaluate(() => intext.apply({...window.popupState,status:'正在翻译'}));
    check(await centeredReadingFocus('#result p'), 'reading focus follows the smaller status text');
    await page.evaluate(() => intext.apply({...window.popupState,result:'## 阅读标题\n\n第二段。'}));
    check(await centeredReadingFocus('#result h2'), 'reading focus follows a Markdown heading');
    await page.evaluate(() => intext.apply({...window.popupState,result:'[参考资料](https://example.invalid/)'}));
    await page.locator('#source').evaluate(el => {
      const selection = getSelection(), range = document.createRange();
      range.selectNodeContents(el);
      selection.removeAllRanges();
      selection.addRange(range);
    });
    await page.keyboard.press('Control+c');
    await checkCopyFailure('long-model-'.repeat(15), popupCaption);
    check(await page.evaluate(() => window.copied) === raw, 'selection copies literal source characters');
    await page.locator('#copy').click();
    await checkCopyFailure('long-model-'.repeat(15), popupCaption);
    await page.locator('#to').focus();
    await page.keyboard.press('ArrowDown');
    check(await page.locator('#languages').evaluate(el => {
      const css = getComputedStyle(el);
      return !el.hidden && el.scrollHeight > el.clientHeight &&
        (el.clientHeight - parseFloat(css.paddingTop) - parseFloat(css.paddingBottom)) % el.firstElementChild.offsetHeight === 0;
    }), 'language menu opens with arrow and displays whole rows');
    await page.waitForFunction(() => [...document.querySelectorAll('.mac-thumb.is-on')].some(t => t._intextScroller.id === 'languages'));
    await page.keyboard.press('End');
    check(await page.evaluate(() => document.activeElement.textContent) === '俄语', 'last language is reachable');
    await page.keyboard.press('Escape');
    check(await focus() === 'to', 'language menu restores its anchor');
    await page.evaluate(() => intext.apply({seq:2,mode:'input',status:'输入翻译',draft:'keep this draft'}));
    check(await page.locator('#swap').isDisabled() &&
      await page.locator('#swap').evaluate(el => Number(getComputedStyle(el).opacity) < 0.5), 'inactive swap is visibly disabled');
    await page.keyboard.press('Control+Enter');
    await warning.waitFor({state:'visible'});
    check(await warning.textContent() === '提交失败，请重试' &&
      await page.locator('#input').inputValue() === 'keep this draft', 'submission failure is visible and preserves draft');

    await load('settings',360,380);
    await page.evaluate(() => {
      window.saves = [];
      window.pywebview = {api:{save:async value => { saves.push(value); return value; }}};
      const input = document.querySelector('#model');
      input.value = 'too early';
      input.dispatchEvent(new Event('change',{bubbles:true}));
      const preview = document.querySelector('#preview-kind');
      preview.value = 'shot';
      preview.dispatchEvent(new Event('change',{bubbles:true}));
      intextSettings.apply({model:'real',shotInput:'image'});
    });
    check(await page.locator('#model').inputValue() === 'real', 'loaded config owns initialization');
    await page.locator('#preview-kind-button').click();
    await page.getByRole('option',{name:'划词翻译'}).click();
    check(await page.evaluate(() => saves.length === 0 && intextSettings.body().messages[1].content === '<选中文字>'), 'preview renders without saving');
    await page.locator('#hotkey-select').click();
    await page.keyboard.press('Control+Alt+Enter');
    await page.locator('#hotkey-shot').click();
    await page.keyboard.press('Control+Alt+Q');
    check(await page.locator('#hotkey-select .keycap-keys').textContent() === 'Ctrl + Alt + Q' &&
      await page.locator('#hotkey-select .keycap-state').textContent() === '无效' &&
      await page.locator('#hotkey-shot .keycap-keys').textContent() === 'Ctrl + Alt + E' &&
      await page.locator('#hotkey-shot .keycap-state').textContent() === '重复' &&
      await page.evaluate(() => saves.length === 0), 'rejected recordings keep active shortcuts and check conflicts');
    await page.mouse.move(100,210);
    await page.mouse.wheel(0,-100);
    const handle = await page.waitForFunction(() => {
      const thumb = [...document.querySelectorAll('.mac-thumb.is-on')].find(e => e._intextScroller.id === 'sheet');
      if (!thumb) return;
      const r = thumb.getBoundingClientRect();
      return {x:r.x+r.width/2,y:r.y+r.height/2,scroll:thumb._intextScroller.scrollTop};
    });
    const start = await handle.jsonValue();
    check(await page.evaluate(({x,y}) => document.elementFromPoint(x,y).classList.contains('mac-thumb'),start), 'settings thumb owns its hit area');
    await page.mouse.move(start.x,start.y);
    await page.mouse.down();
    await page.mouse.move(start.x,Math.max(20,start.y-44),{steps:4});
    await page.mouse.up();
    check(await page.locator('#sheet').evaluate((e,before) => e.scrollTop < before,start.scroll), 'settings thumb drag scrolls');
    await page.locator('#source-button').click();
    check(await page.locator('#menu-source').evaluate(el => {
      const css = getComputedStyle(el);
      return !el.hidden && (el.clientHeight - parseFloat(css.paddingTop) - parseFloat(css.paddingBottom)) % el.firstElementChild.offsetHeight === 0;
    }), 'settings dropdown displays whole rows');
    await page.keyboard.press('Escape');
    await page.locator('.combo .menu-btn').focus();
    check(await page.locator('.combo .menu-btn').evaluate(el =>
      el.matches(':focus-visible') && getComputedStyle(el).backgroundColor !== 'rgba(0, 0, 0, 0)'
    ), 'combo dropdown arrow shows distinct keyboard focus');

    await load('shot-overlay',320,240);
    await page.evaluate(() => {
      window.pywebview = {api:{copy_text:async () => false}};
      const text = '窄区域。'.repeat(100), image = document.createElement('canvas').toDataURL();
      intextShot.apply({seq:1,busy:true});
      intextShot.apply({seq:1,width:1920,height:1080,image,text,model:'fixture-model',blocks:[
        {text,original:'Original',left:8,top:8,width:10,height:2.5,fontSize:18,color:'#302b25',background:'#fff6dc'}]});
    });
    check(await live.textContent() === '翻译完成', 'overlay announces completion');
    const region = page.locator('#labels .region');
    const reading = page.locator('#reading');
    await region.focus();
    await page.keyboard.down('Space');
    check(await page.locator('#original-labels').isVisible() && await focus() === 'viewport', 'comparison has stable interim focus');
    await page.keyboard.up('Space');
    check(await region.evaluate(e => document.activeElement === e),'comparison restores region focus');
    await page.keyboard.press('Enter');
    check(await focus() === 'reading' && await reading.evaluate(e => !e.hidden && e.scrollHeight > e.clientHeight &&
      e.clientHeight <= e.parentElement.clientHeight && e.textContent === '窄区域。'.repeat(100)), 'clipped region opens scrollable full text');
    check(await centeredReadingFocus('#reading p'), 'full screenshot reading aligns the cue with its first line');
    await page.keyboard.down('Space');
    await page.keyboard.up('Space');
    check(await focus() === 'reading' && await reading.isVisible(), 'comparison preserves reading view');
    await page.keyboard.press('Escape');
    check(await reading.isHidden() && await region.evaluate(e => document.activeElement === e), 'Escape returns to the region');
    await region.hover();
    await page.locator('#tooltip').waitFor({state:'visible'});
    check(await page.locator('#tooltip').evaluate(el => el.getBoundingClientRect().bottom <
      document.getElementById('viewport').getBoundingClientRect().bottom), 'region hover remains visible without covering the toolbar');
    await page.locator('#full-text').click();
    check(await reading.isVisible(), 'full text has a mouse-reachable footer action');
    const overlayCaption = await modelName.boundingBox();
    await page.locator('#copy').click();
    await checkCopyFailure('fixture-model', overlayCaption);
    check(await modelStyle(), 'overlay model settings uses the same compact glyph');

    await load('tray-menu',248,160);
    await page.evaluate(() => {
      window.actions = [];
      window.pywebview = {api:{activate:async action => { actions.push(action); },hide:()=>actions.push('hide')}};
      intextTray.open({startup:false});
    });
    await page.waitForFunction(() => document.hasFocus() && document.activeElement.dataset.action === 'input' &&
      Number(getComputedStyle(document.querySelector('.menu')).opacity) > 0);
    check(await page.locator('[data-action="input"]').evaluate(el =>
      getComputedStyle(el).backgroundColor === 'rgba(0, 0, 0, 0)'
    ), 'tray open keeps first item visually quiet until keyboard navigation');
    await page.keyboard.press('Enter');
    await page.waitForFunction(() => actions.length === 1);
    await page.keyboard.press('End');
    await page.keyboard.press('Enter');
    await page.waitForFunction(() => actions.length === 2);
    await page.keyboard.press('Tab');
    await page.waitForFunction(() => actions.length === 3);
    check(await page.evaluate(() => actions.join(',') === 'input,quit,hide'), 'tray starts focused and supports keyboard navigation');

    await page.emulateMedia({forcedColors:'active',colorScheme});
    await load('settings',480,600);
    await page.evaluate(() => intextSettings.apply({fields:{temperature:{enabled:true,value:'1'}}}));
    check(await page.evaluate(() => {
      const dot = document.querySelector('#stash'), surface = document.querySelector('.sheet');
      const switches = [...document.querySelectorAll('.switch')].slice(0,2);
      const rule = document.querySelector('.rule');
      switches[0].focus();
      return getComputedStyle(dot,'::before').backgroundColor !== getComputedStyle(surface).backgroundColor &&
        switches.every(el => getComputedStyle(el,'::after').backgroundColor !== getComputedStyle(el).backgroundColor) &&
        getComputedStyle(rule).backgroundColor !== getComputedStyle(surface).backgroundColor &&
        getComputedStyle(switches[0]).outlineStyle === 'solid';
    }), 'forced colors retain dot, switches, dividers, and focus');
    for (const [file, width, height] of [['popup', 460, 312], ['shot-overlay', 320, 240]]) {
      await load(file, width, height);
      check(await page.locator('#panel').evaluate(el => {
        const css = getComputedStyle(el);
        return css.borderTopStyle === 'solid' && parseFloat(css.borderTopWidth) >= 1 && css.backgroundColor !== 'rgba(0, 0, 0, 0)';
      }), file + ' forced colors retain glass surface and border');
    }
  }
};
