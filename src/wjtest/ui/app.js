// wjtest's web UI: the node's management console. Its parts are the modules
// in ui/app/, loaded here in the order they were written; once all are in, the page starts.
// (Each module's own start-up is in its start(): a module in an import cycle is evaluated before
// those it uses, so code run as it loads could meet their names not yet set.)
import "./app/core.js";
import "./app/helpers.js";
import { start as screentoolsStart } from "./app/screentools.js";
import "./app/runningtabs.js";
import { start as viewsStart } from "./app/views.js";
import "./app/hardware.js";
import { start as machinesStart } from "./app/machines.js";
import "./app/dashboard.js";
import "./app/addmachine.js";
import "./app/addenv.js";
import "./app/adddevice.js";
import { start as dockerStart } from "./app/docker.js";
import "./app/environments.js";
import "./app/library.js";
import "./app/fileview.js";
import "./app/toolsets.js";
import "./app/dockerparts.js";
import { start as startinputStart } from "./app/startinput.js";
import "./app/startwhere.js";
import "./app/startplan.js";
import "./app/start.js";
import "./app/examples.js";
import { start as activityStart } from "./app/activity.js";
import "./app/containers.js";
import { start as errorsStart } from "./app/errors.js";
import "./app/settings.js";
import "./app/running.js";
import "./app/labactivity.js";
import "./app/routing.js";
import { start as workbenchStart } from "./app/workbench.js";
import { start as disksStart } from "./app/disks.js";
import { start as themeStart, init } from "./app/theme.js";
import "./app/blueprints.js";
import "./app/addimage.js";
import "./app/newblueprint.js";
import "./app/toolpicker.js";
import { start as highlightStart } from "./app/highlight.js";
import "./app/install.js";
import "./app/hostscreen.js";
import "./app/limits.js";
import "./app/licences.js";
import "./app/hostenvdetail.js";

screentoolsStart();
viewsStart();
machinesStart();
dockerStart();
startinputStart();
activityStart();
errorsStart();
workbenchStart();
disksStart();
themeStart();
highlightStart();
init();
