'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

test('15,000 authorized fixture cards finish without traversing the rest of the gallery', async () => {
  const keys = Array.from({length: 15000}, (_, index) => 'owned-' + index);
  let count = 0, authorized = 0, reads = 0, time = 1, menu;
  const element = (text, click) => ({
    getClientRects: () => [1], getAttribute: () => text, dispatchEvent() {}, click,
  });
  const cardAt = index => {
    const img = {key: keys[index], isConnected: true};
    const del = element('Delete', () => { assert.equal(authorized, index+1); img.isConnected=false; count++; menu=null; });
    const more = element('More', () => { menu = {...element(''),querySelectorAll:() => [del],contains: item => item === del}; });
    const card = {querySelector:() => null,querySelectorAll:() => [more],scrollIntoView(){},dispatchEvent(){}};
    img.closest = () => card;
    return img;
  };
  const container = {querySelectorAll() {
    reads++;
    assert.ok(count < keys.length, 'no need to visit unrelated cards after the last verified removal');
    return [cardAt(count)];
  }};
  const context = {
    MetaCore: {identity:key=>key},
    MetaGallery: {library:()=>({container}),scrollContainer:()=>({scrollTop:0}),candidate:img=>({url:img.key})},
    document: {querySelector:()=>null,querySelectorAll:()=>menu ? [menu] : []},
    MouseEvent:class{}, PointerEvent:class{}, Date:{now:()=>time},
    setTimeout(fn,ms){time+=ms;queueMicrotask(fn);},
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname,'..','cleanup.js'),'utf8'),context);
  const result = await context.MetaMediaCleanup.run(keys,{
    guard:async()=>{},
    authorize:async request=>{assert.equal(request[0], keys[authorized]);authorized++;return request;},
  });
  assert.equal(result.cleanup_complete,true);
  assert.equal(result.removed_keys.length,15000);
  assert.equal(result.absent_keys.length,0);
  assert.equal(authorized,15000);
  assert.equal(reads,15000);
});

