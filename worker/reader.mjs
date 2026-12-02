// Only this gateway knows the R2 binding. Shared links grant GET/HEAD access.
const baseHeaders = {
  "Cache-Control": "private, no-store",
  "Referrer-Policy": "no-referrer",
  "X-Robots-Tag": "noindex, nofollow, noarchive",
  "X-Content-Type-Options": "nosniff",
  "Access-Control-Allow-Origin": "*",
};

function reply(body, status = 200, headers = {}) {
  return new Response(body, {status, headers: {...baseHeaders, ...headers}});
}

async function authorized(key, expected) {
  if (!key || !expected) return false;
  const hash = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(key));
  const actual = Array.from(new Uint8Array(hash), value => value.toString(16).padStart(2, "0")).join("");
  let difference = actual.length ^ expected.length;
  for (let i = 0; i < actual.length; i++) difference |= actual.charCodeAt(i) ^ (expected.charCodeAt(i) || 0);
  return difference === 0;
}

export default {
  async fetch(request, env) {
    try {
      const url = new URL(request.url);
      const parts = url.pathname.split("/");
      if (!await authorized(parts[1], env.READER_KEY_SHA256)) return reply("Not found", 404);
      if (!["GET", "HEAD"].includes(request.method)) return reply("Read-only access", 405, {Allow: "GET, HEAD"});
      let path;
      try { path = decodeURIComponent(parts.slice(2).join("/")) || "README.md"; }
      catch { return reply("Not found", 404); }
      if (path.split("/").some(part => !part || part === "." || part === "..") || path.includes("\\") || path.includes("\0")) return reply("Not found", 404);
      const at = url.searchParams.get("at");
      if (at && !/^[a-f0-9]{40}$/.test(at)) return reply("Invalid commit", 400);
      const current = at ? {commit: at} : await (await env.ARCHIVE.get("reader/current.json"))?.json();
      if (!current?.commit) return reply("Archive has not been published", 503);
      if (!/^[a-f0-9]{40}$/.test(current.commit)) return reply("Invalid archive state", 503);
      const manifestObject = await env.ARCHIVE.get(`reader/manifests/${current.commit}.json`);
      if (!manifestObject) return reply("Snapshot not found", 404);
      const manifest = await manifestObject.json();
      if (path === "health.json") return reply(request.method === "HEAD" ? null : JSON.stringify({commit: manifest.commit, published_at: manifest.published_at, files: Object.keys(manifest.files).length}), 200, {"Content-Type": "application/json", "X-Archive-Commit": manifest.commit});
      let key, contentType, checksum, download = false;
      if (/^media\/sha256\/[a-f0-9]{2}\/[a-f0-9]{64}$/.test(path)) {
        key = path.slice("media/".length);
        if (key.split("/")[1] !== key.split("/")[2].slice(0, 2)) return reply("Not found", 404);
        download = true;
      } else {
        const file = manifest.files[path];
        if (!file || !/^reader\/objects\/[a-f0-9]{64}$/.test(file.key)) return reply("Not found", 404);
        ({key, content_type: contentType, sha256: checksum} = file);
        download = path === "archive.tar.gz";
      }
      const object = request.method === "HEAD" ? await env.ARCHIVE.head(key) : await env.ARCHIVE.get(key);
      if (!object) return reply("Not found", 404);
      const headers = {"Content-Type": contentType || object.httpMetadata?.contentType || "application/octet-stream", "Content-Length": String(object.size), "X-Archive-Commit": manifest.commit};
      const sha256 = checksum || object.customMetadata?.sha256;
      if (sha256) headers["X-Content-SHA256"] = sha256;
      if (object.httpEtag) headers.ETag = object.httpEtag;
      if (download) headers["Content-Disposition"] = "attachment";
      return reply(request.method === "HEAD" ? null : object.body, 200, headers);
    } catch {
      return reply("Archive temporarily unavailable", 503);
    }
  },
};
