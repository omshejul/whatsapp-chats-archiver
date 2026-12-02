import assert from "node:assert/strict";
import {test} from "node:test";
import {createHash} from "node:crypto";
import reader from "../worker/reader.mjs";

const token = "synthetic-test-access-key";
const commit = "a".repeat(40);
const digest = "b".repeat(64);
const key = `reader/objects/${digest}`;
const media = `sha256/${digest.slice(0, 2)}/${digest}`;
const raw = ' {"success":true,"data":{"messages":[]}}\n';
function setup() {
  const calls = [];
  const manifest = {commit, published_at: "2026-11-17T18:00:00Z", files: {"index.json": {key, content_type: "application/json", sha256: digest}}};
  const env = {READER_KEY_SHA256: createHash("sha256").update(token).digest("hex"), ARCHIVE: {
    async get(path) {
      calls.push(path);
      if (path === "reader/current.json") return {json: async () => ({commit})};
      if (path === `reader/manifests/${commit}.json`) return {json: async () => manifest};
      if ([key, media].includes(path)) return {body: raw, size: Buffer.byteLength(raw), customMetadata: {sha256: digest}};
      return null;
    },
    async head(path) { return this.get(path); },
  }};
  const request = (path, options) => reader.fetch(new Request(`https://reader.example/${path}`, options), env);
  return {calls, request};
}

test("invalid or missing capability never reads private storage", async () => {
  const {calls, request} = setup();
  for (const path of ["index.json", "wrong/index.json", ""]) assert.equal((await request(path)).status, 404);
  assert.equal(calls.length, 0);
});

test("every write method is denied even with a valid capability", async () => {
  const {calls, request} = setup();
  for (const method of ["POST", "PUT", "PATCH", "DELETE", "OPTIONS"]) assert.equal((await request(`${token}/index.json`, {method})).status, 405);
  assert.equal(calls.length, 0);
});

test("raw files preserve bytes and avoid caching and referrer leaks", async () => {
  const {request} = setup();
  const result = await request(`${token}/index.json`);
  assert.equal(await result.text(), raw);
  assert.equal(result.headers.get("Cache-Control"), "private, no-store");
  assert.equal(result.headers.get("Referrer-Policy"), "no-referrer");
  assert.equal(result.headers.get("X-Archive-Commit"), commit);
});

test("HEAD supports checking files without returning bytes", async () => {
  const {request} = setup();
  const result = await request(`${token}/index.json`, {method: "HEAD"});
  assert.equal(result.status, 200);
  assert.equal(await result.text(), "");
});

test("media is streamed as an attachment and arbitrary keys stay inaccessible", async () => {
  const {request} = setup();
  const result = await request(`${token}/media/${media}`);
  assert.equal(await result.text(), raw);
  assert.equal(result.headers.get("Content-Disposition"), "attachment");
  assert.equal((await request(`${token}/media/reader/current.json`)).status, 404);
  assert.equal((await request(`${token}/var/writer.env`)).status, 404);
});

test("snapshots can be pinned and unknown commits return no files", async () => {
  const {request} = setup();
  assert.equal((await request(`${token}/index.json?at=${commit}`)).status, 200);
  assert.equal((await request(`${token}/index.json?at=${"c".repeat(40)}`)).status, 404);
  assert.equal((await request(`${token}/index.json?at=invalid`)).status, 400);
});
