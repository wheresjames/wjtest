// wjtest's web UI: Start's examples: projects wjtest knows how to build, each a recipe shipped
// with wjtest (src/wjtest/recipes/examples). They're listed in Start's sidebar (Examples, in
// startinput.js); one opens in Start's form (#/start/example/<name>, start.js): run it as it
// is, or change it and save it as a recipe of your own. (ui/app.js loads the modules.)
import { api } from "./helpers.js";
import { startExamples } from "./startinput.js";

export async function loadExamples() {
  const l = await api("/examples", { where: "" }).catch(() => null);
  if (l) startExamples.list = l;
  return startExamples.list;
}
