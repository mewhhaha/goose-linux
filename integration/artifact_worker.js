let calls = 0;
export default {
  async fetch(request) {
    calls++;
    const path = new URL(request.url).pathname;
    if (path === "/unbound") return fetch("https://unbound.invalid/");
    const body = await request.text();
    return new Response(request.method + " " + path + " " + body, {
      status: request.method === "POST" ? 201 : 200,
      headers: { "x-calls": String(calls) }
    });
  }
};
