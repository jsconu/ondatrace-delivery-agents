import http from "node:http";
import { readFile } from "node:fs/promises";

const fixture = await readFile(new URL("./host.html", import.meta.url), "utf8");
const app = await readFile(new URL("../../../src/pmo_agents/mcp_app.html", import.meta.url), "utf8");
const server = http.createServer((request, response) => {
  response.setHeader("Content-Type", "text/html; charset=utf-8");
  if (request.url === "/app") {
    response.setHeader("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; font-src data:; connect-src 'none'");
    response.end(app);
  } else response.end(fixture);
});
server.listen(4173, "127.0.0.1");
