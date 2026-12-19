import { createServer } from "node:http";

const port = Number(process.env.PORT ?? 3000);

createServer((_req, res) => {
  res.writeHead(200, { "Content-Type": "application/json" });
  res.end(JSON.stringify({ status: "ok", service: "web-stub" }));
}).listen(port, "0.0.0.0");
