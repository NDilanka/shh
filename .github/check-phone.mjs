import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFileSync} from 'node:fs';

const hex = text => Buffer.from(text).toString('hex');
const sha = text => createHash('sha256').update(text).digest('hex');
const {instance:{exports:api}} = await WebAssembly.instantiate(readFileSync(process.argv[2]));
const capacity = 256 * 1024;
const input = api.blood_alloc(capacity, 16);
const output = api.blood_alloc(capacity, 16);
const head = `E1\t01\trequest\t1\tdroid\t${hex('session')}\t${hex('rpc')}\t${hex('tool')}\n`;
const command = 'cat a.txt';
const key = '11'.repeat(32);

function request(rows) {
  const content = [sha(head), hex(command), hex(head + rows), hex('.'), hex('one run, write workspace')].join('|');
  const revision = sha(content);
  return {revision,question:`Q1|${revision}|${content}`};
}

function step(event, q, baseline = '', seen = '') {
  const data = Buffer.from([event, '', key, `V1!nonce!${q.question}!pending!!`,
    '', '', '', '', q.revision, baseline, seen].join('\n'));
  new Uint8Array(api.memory.buffer, input, data.length).set(data);
  const n = api.device(input, data.length, output, capacity);
  assert(n <= capacity);
  return Buffer.from(api.memory.buffer, output, n).toString();
}

const q = request(`F\t0600\t${hex('a.txt')}\t${hex('a harmless line\n')}\n`);
const review = step('question', q);
assert.match(review, /First request\. There's no earlier run to compare with\./);
assert.match(review, /Workspace files.*a\.txt.*a harmless line/s);
assert.match(review, /id='review-end'/);
assert.match(review, /data-action='approve'.* disabled>/);
assert.equal(step('approve', q), '');
assert.equal(step('approve', q, '', '12'.repeat(32)), '');
assert.equal(step('deny', q), `A1!${key}!deny!${q.question}`);
assert.equal(step('approve', q, '', q.revision), `A1!${key}!approve!${q.question}`);

const pin = '9a'.repeat(32);
const imported = request(`B1\t${pin}\n`);
const project = step('question', imported, pin);
assert.match(project, /You chose this version on your computer\. Its files aren't shown here/);
assert.doesNotMatch(project, /Workspace files|id='review-end'/);
assert.equal(step('approve', imported), '');
assert.equal(step('approve', imported, pin), `A1!${key}!approve!${imported.question}`);

const bad = request(`F\t0600\t${hex('a.txt')}\t00\n`);
assert.equal(step('question', bad), '');
assert.equal(step('approve', bad, '', bad.revision), '');
console.log('Phone Wasm: complete review, revision-bound approval, immediate denial, pinned baseline and unsupported input passed');
