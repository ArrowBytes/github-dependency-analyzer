// import commented from 'line-comment';
/* import block from 'block-comment';
   require('still-comment') */
const url = "http://example.com/a"; const a = require('after-url');
const single = 'it\'s // not a comment'; const b = require('after-escaped-quote');
const re = /\/\/[a-z'"]+/gi; const c = require('after-regex');
const cls = /[/]/; const d = require('after-class');
const half = 10 / 2; const e = require('after-division'); // and / again
const tpl = `line ${require('in-template')} // ${`inner ${import('nested-dynamic')}`}`;
const f = require('after-template');
const computed = require(name);
const fromTemplate = import(`./pages/${page}.js`);
obj.require('member-call');
myrequire('not-require');
const text = "require('inside-string')";
const unclosed = 'no end
const g = require('after-unclosed');
