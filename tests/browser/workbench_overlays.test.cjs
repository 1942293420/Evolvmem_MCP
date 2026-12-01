const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const assets = process.env.CONSOLE_V2_ROOT || path.resolve(__dirname, '../../evolvmem/web_static/v2');

function fixture() {
  const nodes = new Map(), events = new Map();
  const document = { activeElement: null, getElementById: id => nodes.get(id) || null,
    querySelector: selector => selector === '.topbar' ? nodes.get('topbar') : null,
    querySelectorAll: () => [], addEventListener: (name, action) => events.set(name, action) };
  function node(id, parent = null) {
    const classes = new Set();
    const el = {id, parent, children: [], inert: false, isConnected: true, classList:{
      add: value => classes.add(value), remove: value => classes.delete(value), contains: value => classes.has(value),
      toggle: (value, on) => on ? classes.add(value) : classes.delete(value),
    }, dataset:{}, innerHTML:'', setAttribute(){},
    contains(target){return target === this || this.children.some(child => child.contains(target));},
    focus(){document.activeElement=this;}, getClientRects(){return [1];},
    querySelector(selector){return selector === '[role="dialog"]' ? this.children[0] : null;},
    querySelectorAll(){return this.children;}};
    if(parent) parent.children.push(el);
    nodes.set(id,el);
    return el;
  }
  document.documentElement=node('html');
  const main=node('workspace-main'), header=node('topbar'), trigger=node('launcher',main);
  for(const kind of ['modal','drawer']) {
    const backdrop=node(kind+'-backdrop'), dialog=node(kind+'-shell',backdrop);
    node(kind+'-close',dialog);node(kind+'-second',dialog);
    node(kind+'-title');node(kind+'-body');
  }
  node('drawer-sub');
  const context=vm.createContext({document,location:{protocol:'http:',hash:''},addEventListener(){},console});
  for(const name of ['state-and-data.js','app-shell.js']) vm.runInContext(fs.readFileSync(path.join(assets,'js',name),'utf8'), context, {filename:name});
  const app=context.EvolvMemV2;
  app.bindEvents();
  const key=(value, options={})=>{const event={key:value,...options,defaultPrevented:false,preventDefault(){this.defaultPrevented=true;}};events.get('keydown')(event);return event.defaultPrevented;};
  return {app,document,header,main,trigger,key,element: id=>nodes.get(id)};
}

test('nested dialogs keep focus inside the top layer and return it to the launcher', () => {
  const {app,document,header,main,trigger,key,element}=fixture();
  trigger.focus();
  app.openDrawer('来源','详情');
  assert.equal(document.activeElement.id,'drawer-close');
  assert.equal(main.inert,true);assert.equal(header.inert,true);
  app.openModal('核对','确认');
  assert.equal(document.activeElement.id,'modal-close');assert.equal(element('drawer-backdrop').inert,true);
  element('modal-second').focus();assert.equal(key('Tab'),true);assert.equal(document.activeElement.id,'modal-close');
  assert.equal(key('Tab',{shiftKey:true}),true);assert.equal(document.activeElement.id,'modal-second');
  key('Escape');assert.equal(element('modal-backdrop').classList.contains('open'),false);
  assert.equal(element('drawer-backdrop').classList.contains('open'),true);assert.equal(document.activeElement.id,'drawer-close');
  key('Escape');assert.equal(main.inert,false);assert.equal(header.inert,false);assert.equal(document.activeElement,trigger);
});

test('Ctrl+K does not replace an editor or open before the session is ready', () => {
  const {app,key,element}=fixture();
  app.openModal('编辑手工经验','保留写作内容');
  key('k',{ctrlKey:true});assert.equal(element('modal-body').innerHTML,'保留写作内容');
  app.closeModal();app.session={isReady:()=>false,dataReady:false};
  key('k',{metaKey:true});assert.equal(element('modal-backdrop').classList.contains('open'),false);
});

test('current nav route is announced and quick jump is not presented as global search', () => {
  const {app,element}=fixture();
  app.state.route='history';
  assert.match(app.renderTopNav(), /aria-current="page"[^>]*data-route="history"|data-route="history"[^>]*aria-current="page"/);
  app.openCmdPalette();
  assert.match(element('modal-title').textContent,/快速跳转/);
  assert.doesNotMatch(element('modal-body').innerHTML,/全局搜索|跨端续接租约|实时动态/);
});
