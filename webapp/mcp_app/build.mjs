import { build } from "esbuild";
import { readFile, writeFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import path from "node:path";

const here = path.dirname(fileURLToPath(import.meta.url));
const result = await build({
  entryPoints: [path.join(here, "app.js")],
  bundle: true,
  write: false,
  format: "esm",
  minify: true,
  legalComments: "inline",
  // The SDK logs protocol payloads in debug output; omit them from the shipped UI.
  drop: ["console"],
  target: "es2022"
});
const script = result.outputFiles[0].text.replaceAll("</script", "<\\/script");
const template = await readFile(path.join(here, "index.html"), "utf8");
const css = await readFile(path.join(here, "style.css"), "utf8") + "\n" + await readFile(path.join(here, "../static/provider-picker.css"), "utf8");
const fonts = [
  ["Bricolage Grotesque", "600 700", "bricolage-grotesque-variable.woff2"],
  ["IBM Plex Sans", "400 700", "ibm-plex-sans-variable.woff2"],
  ["IBM Plex Mono", "500", "ibm-plex-mono-500.woff2"]
];
// Existing OFL-licensed brand fonts are embedded to keep the resource offline and CSP bounded.
const fontCss = (await Promise.all(fonts.map(async ([family, weight, file]) => {
  const bytes = await readFile(path.join(here, "../static/fonts", file));
  return `@font-face{font-family:"${family}";font-style:normal;font-weight:${weight};font-display:swap;src:url(data:font/woff2;base64,${bytes.toString("base64")}) format("woff2")}`;
}))).join("\n");
const html = template.replace("<!-- APP_STYLE -->", () => "<style>" + fontCss + "\n" + css + "</style>")
  .replace("<!-- APP_SCRIPT -->", () => '<script type="module">' + script + "</script>");
await writeFile(path.resolve(here, "../../src/pmo_agents/mcp_app.html"), html);
