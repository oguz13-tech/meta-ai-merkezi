'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const source=fs.readFileSync(path.join(__dirname,'..','production.js'),'utf8');
const match=source.match(/  function exhaustedImageQuota\(answer\)\{[\s\S]*?\n  \}/);
assert.ok(match);
const exhausted=vm.runInNewContext('('+match[0]+')');
for(const answer of [
  'Görsel üretim kotası şu an dolduğu için isteğini hemen işleyemedim',
  'Şu an görsel üretim kotam dolduğu için',
  'Görsel üretim kotası dolduğu için',
  'Şu anda görsel üretim kotası dolu olduğu için render alamadım.',
  'Görsel üretim kotası şu anda dolu.',
  'You have reached your image generation limit',
  'Image quota is currently exhausted'
])assert.equal(exhausted(answer),true,answer);
for(const answer of ['Görsel hazır','Ürünün dolgu malzemesi koton','Görsel üretim kotası bilgisi mevcut','Kota dolarsa sonra dene','Yeni kot pantolon görselini oluşturamıyorum'])assert.equal(exhausted(answer),false,answer);
console.log('12 quota-text fixtures passed');
