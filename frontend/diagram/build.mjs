import { build, transform } from "esbuild";
import { readFile, readdir } from "node:fs/promises";
import { fileURLToPath } from "node:url";

const root = new URL("./", import.meta.url);
const lock = JSON.parse(await readFile(new URL("package-lock.json", root), "utf8"));
const licenses = await Promise.all(Object.entries(lock.packages)
  .filter(([name, info]) => name && !info.dev)
  .map(async ([name]) => {
    const directory = new URL(`${name}/`, root);
    const files = await readdir(directory);
    const file = files.find(item => /^licen[cs]e(?:\.|$)/i.test(item));
    if (!file) throw new Error(`Missing license in ${name}`);
    const license = await readFile(new URL(file, directory), "utf8");
    const normalized = license.split(/\r?\n/).map(line => line.trimEnd()).join("\n").trim();
    return `${name.replace(/^node_modules\//, "")}\n${normalized}`;
  }));
const notices = `/*! Third-party licenses\n${licenses.join("\n\n").replaceAll("*/", "* /")}\n*/`;

await build({
  absWorkingDir: fileURLToPath(root),
  entryPoints: ["src/index.jsx"],
  outfile: "../../custom_components/hass_nilm/frontend/diagram.js",
  bundle: true,
  minify: true,
  target: "es2022",
  format: "esm",
  jsx: "automatic",
  legalComments: "eof",
  define: { "process.env.NODE_ENV": '"production"' },
  banner: { js: notices },
  plugins: [{
    name: "inline-diagram-styles",
    setup(plugin) {
      plugin.onLoad({ filter: /\.css$/ }, async ({ path }) => {
        const source = await readFile(path, "utf8");
        const { code } = await transform(source, { loader: "css", minify: true });
        return { contents: code, loader: "text" };
      });
    },
  }],
});
