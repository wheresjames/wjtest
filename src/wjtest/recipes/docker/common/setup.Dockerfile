# wjtest's setup on a target's base image: what wjtest needs to run a
# desktop session in a container and drive it (Xvfb, D-Bus, an audio sink, VNC, the checks'
# tools, the session scripts, the window manager's start, wjtest's GNOME Shell extension).
# Built as wjtest-<target> on wjtest-<target>:base; a project's image goes on this one.
#
# Its context (providers/container.py _context): docker/common/, gnome/, the target's
# blueprint's wm script as wm.sh, and blueprint/ (its after-setup.sh hook, when it has one,
# run last).
ARG BASE
FROM ${BASE}
ARG TARGET
ARG DRIVER=x11
COPY docker/common/ /wjtest/
RUN WJTEST_DRIVER=${DRIVER} sh /wjtest/install.sh
COPY gnome/ /wjtest/gnome/
COPY wm.sh /wjtest/wm.sh
COPY blueprint/ /wjtest/blueprint/
RUN [ ! -f /wjtest/blueprint/after-setup.sh ] || (cd /wjtest/blueprint && sh ./after-setup.sh)
ENV WJTEST_TARGET=${TARGET} WJTEST_DRIVER=${DRIVER}
ENTRYPOINT ["sh", "/wjtest/session.sh"]
