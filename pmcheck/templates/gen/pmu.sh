#!/bin/bash
# portmaster-unity's launcher, as `pmu port new` writes it (wild1walker/portmaster-unity, MIT,
# setup-rs/templates/{mono-arm64,il2cpp-arm64,apk}/launcher.sh, commit a2db69f). The code lines are
# the template's own, so the lines match. Each comment is pmcheck's short note for the code below it,
# up to the next comment. @@NAME@@ is a value `port new` fills in. Refresh this file when the
# template changes. The site's 'Unity' template is still the standard: a line it has needs no note here.

# the game's video decoder access: dArkOS/ArkOS keep Rockchip's decoder nodes root-only, so the launcher opens them to the video group for libpmhwdec (pmhwdec/) and puts them back on exit
pmhwdec_nodes=()
if [ -d "$GAMEDIR/pmhwdec" ]; then
  for n in /dev/vpu_service /dev/hevc_service; do
    { [ -e "$n" ] && ! { [ -r "$n" ] && [ -w "$n" ]; }; } || continue
    o=$(stat -c '%u:%g:%a' "$n") || continue
    $ESUDO chgrp video "$n" && $ESUDO chmod 660 "$n" && pmhwdec_nodes+=("$n:$o") && echo "$n: opened to the video group (was $o)"
  done
fi
pmhwdec_restore() {
  local e n o
  for e in "${pmhwdec_nodes[@]}"; do
    n=${e%%:*}; o=${e#*:}
    $ESUDO chown "${o%:*}" "$n"; $ESUDO chmod "${o##*:}" "$n"; echo "$n: put back ($o)"
  done
  pmhwdec_nodes=()
}
trap 'pmhwdec_restore; pm_message_end' EXIT

# the first-launch setup through PortMaster's patcher, and the message when the game isn't set up
if [ ! -f "$GAMEDIR/@@READY@@" ]; then
  if [ -f "$GAMEDIR/setup/patchscript" ] && [ -f "$controlfolder/utils/patcher.txt" ]; then
    export GAMEDIR DEVICE_ARCH controlfolder
    chmod +x "$GAMEDIR/setup/patchscript"
    export PATCHER_FILE="$GAMEDIR/setup/patchscript"
    [ -f "$GAMEDIR/setup/questions.lua" ] && export PATCHER_QUESTIONS="$GAMEDIR/setup/questions.lua"
    source "$controlfolder/utils/patcher.txt"
    cd "$GAMEDIR"
  fi
  if [ ! -f "$GAMEDIR/@@READY@@" ]; then
    if [ -f "$GAMEDIR/setup/patchscript" ]; then
    fi
  fi
fi

# the apk route: which of the game's Android players the setup installed (android_package.json)
ABI=$(sed -n 's/^ *"abi": *"\([^"]*\)".*/\1/p' "$GAMEDIR/android_package.json" 2>/dev/null | head -1)
UA_HOST=ua_host64
if [ "$ABI" != arm64-v8a ]; then
fi

# ua_host's speed layers (docs/runtime.md): the learnt method list, the GPU program cache, one buffer for dynamic geometry, Unity's GLES buffer pool, waiting for the last present at the frame's end
export UA_JIT_WARM=read
export UA_GL_PROGCACHE=1
export UA_GL_ARENA=1
export UA_GLES_POOL=1
export UA_PRESENT_SYNC=end
# a line of frame statistics every 10 s in log.txt
export UA_FPS=${UA_FPS:-10}
# the game's own ua_host options (port.env) and the setup's answers that apply in play
[ -f "$GAMEDIR/port.env" ] && source "$GAMEDIR/port.env"
[ -f "$GAMEDIR/answers.env" ] && source "$GAMEDIR/answers.env"
# a Wwise or FMOD game: ua_host's own player for the banks the setup converted
[ -d "$GAMEDIR/wwise" ] && export UA_WWISE_DATA="${UA_WWISE_DATA-$GAMEDIR/wwise}"
[ -d "$GAMEDIR/fmod" ] && export UA_FMOD_DATA="${UA_FMOD_DATA-$GAMEDIR/fmod}"
# ua_host is the program the port starts
chmod +x "$GAMEDIR/ua_host"
# libpmhwdec's Allwinner decoder helper, where the port ships pmhwdec/
[ -f "$GAMEDIR/pmhwdec/pmhwdec-cedard" ] && chmod +x "$GAMEDIR/pmhwdec/pmhwdec-cedard"

# the learning run (docs/porting.md, "Learnt at setup"): once per build the game runs by itself in a throwaway folder to list the methods Mono compiles and the GPU programs it links; play then only reads that list
learn_stamp="$(cksum < "$GAMEDIR/ua_host" | cut -d' ' -f1) $(cksum < "$0" | cut -d' ' -f1) $(stat -c %Y "$GAMEDIR/@@READY@@" 2>/dev/null)"
learn_stamp="$(cksum < "$GAMEDIR/$UA_HOST" | cut -d' ' -f1) $(cksum < "$0" | cut -d' ' -f1) $(stat -c %Y "$GAMEDIR/@@READY@@" 2>/dev/null)"
if [ "${UA_LEARN:-1}" != 0 ] && [ "$(cat "$GAMEDIR/data/learn.stamp" 2>/dev/null)" != "$learn_stamp" ]; then
  mkdir -p "$GAMEDIR/data" && echo "$learn_stamp" > "$GAMEDIR/data/learn.stamp"
  learn_secs=${UA_LEARN_SECS:-90}; learn_max=${UA_LEARN_KILL_SECS:-$((learn_secs + 60))}
  L="$GAMEDIR/.learn"; rm -rf "$L"
  mkdir -p "$L/data" "$L/home" "$L/xdg/config" "$L/xdg/data" "$L/xdg/cache" "$L/xdg/state"
  chmod +x "$GAMEDIR/ua_host"
  chmod +x "$GAMEDIR/$UA_HOST"
  ( export UA_DATA_DIR="$L/data" HOME="$L/home" XDG_CONFIG_HOME="$L/xdg/config" XDG_DATA_HOME="$L/xdg/data" \
      XDG_CACHE_HOME="$L/xdg/cache" XDG_STATE_HOME="$L/xdg/state" UA_JIT_WARM=learn UA_GL_PROGCACHE=1 \
      UA_LEARN_SECS="$learn_secs" SDL_AUDIODRIVER=dummy ANDROID_SLES_OUTPUT=none
    unset UA_AUDIO AUDIODEV ANDROID_SLES_PIPE_CMD UA_INPUT_SCRIPT
    [ -n "${UA_LEARN_SCRIPT:-}" ] && export UA_INPUT_SCRIPT="$UA_LEARN_SCRIPT"
    exec setsid "./ua_host" "$GAMEDIR" ) > "$GAMEDIR/learn.log" 2>&1 < /dev/null &
    exec setsid "./$UA_HOST" "$GAMEDIR" ) > "$GAMEDIR/learn.log" 2>&1 < /dev/null &
  learn_pid=$!; t=0
  while kill -0 "$learn_pid" 2>/dev/null && [ "$t" -lt "$learn_max" ]; do command sleep 1; t=$((t + 1)); done
  if kill -0 "$learn_pid" 2>/dev/null; then
    kill -TERM -- "-$learn_pid" 2>/dev/null; command sleep 5; kill -KILL -- "-$learn_pid" 2>/dev/null
    wait "$learn_pid" 2>/dev/null; learn_rc=killed
  else
    wait "$learn_pid" 2>/dev/null; learn_rc=$?
  fi
  if [ "$learn_rc" = 0 ]; then
    [ -s "$L/data/jitwarm.txt" ] && mv -f "$L/data/jitwarm.txt" "$GAMEDIR/data/jitwarm.txt"
    for c in UnityShaderCache ua_progcache; do
      [ -d "$L/data/cache/$c" ] || continue
      mkdir -p "$GAMEDIR/data/cache/$c"
      for f in "$L/data/cache/$c"/*; do [ -f "$f" ] && mv -f "$f" "$GAMEDIR/data/cache/$c/"; done
    done
  fi
  rm -rf "$L"
fi
