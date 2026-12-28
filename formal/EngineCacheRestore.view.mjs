export const title = "AdaptRun Engine Cache, DB Restore, and Sync Concurrency";

const outcomeLabel = (acts, well, cfg, ver) => {
  const torn = acts !== well;
  const skew = acts === "restored" && cfg !== "restored";
  const poisoned = ver === 0 && (acts !== "v0" || well !== "v0");
  if (torn && poisoned) return "torn and stale-keyed";
  if (torn) return "torn";
  if (skew && poisoned) return "config-skewed and stale-keyed";
  if (skew) return "config-skewed";
  if (poisoned) return "stale-keyed";
  return "consistent";
};

export const state = (v) => {
  let reader = "Idle";
  if (v.rPc === "locked") {
    reader = "Keyed (awaiting reads)";
  } else if (v.rPc === "read_acts") {
    reader = `Read activities (${v.rActs})`;
  } else if (v.rPc === "computed") {
    reader = `Built (${outcomeLabel(v.rActs, v.rWell, v.rCfg, v.rVer)})`;
  } else if (v.rPc === "done") {
    reader = `Served (${outcomeLabel(v.rResult.acts, v.rResult.well, v.rResult.cfg, v.rVer)})`;
  }

  const restore = {
    idle: "Idle",
    locked: "Holding sync lock",
    copied: "Copied backup (imported secrets committed)",
    scrubbed: "Scrubbed secrets (version unbumped)",
    bumped: "Version bumped (old cfg in memory)",
    done: "Done",
  }[v.wPc];

  const sync = {
    idle: "Idle",
    locked: "Holding sync lock",
    saved_acts: "Committed activities only",
    done: "Done",
  }[v.sPc];

  return { Reader: reader, Restore: restore, Sync: sync };
};

export const step = (action, from, to) => {
  switch (action) {
    case "ReaderStartMiss":
      return "request snapshots cfg and cache key";
    case "ReaderReadActivities":
      return `request reads activities (${to.rActs})`;
    case "ReaderReadWellness":
      return `request reads wellness (${to.rWell}) -> ${outcomeLabel(to.rActs, to.rWell, to.rCfg, to.rVer)}`;
    case "ReaderStoreAndReturn":
      return "request caches and serves entry";
    case "RestoreAcquire":
      return "restore acquires sync lock";
    case "RestoreCopyPages":
      return "restore copies backup pages onto live DB";
    case "RestoreScrubSecrets":
      return "restore scrubs imported secrets and restores live keys";
    case "RestoreBumpVersion":
      return "restore bumps engine version";
    case "RestoreReloadCfgAndRelease":
      return "restore reloads in-memory cfg and releases lock";
    case "SyncAcquire":
      return "sync acquires sync lock";
    case "SyncSaveActivities":
      return "sync commits activities and bumps version";
    case "SyncSaveWellnessAndRelease":
      return "sync commits wellness, bumps version, and releases lock";
    case "Done":
      return null;
    default:
      return action;
  }
};
