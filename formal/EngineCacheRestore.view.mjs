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
    reader = "Keyed (awaiting WAL snapshot)";
  } else if (v.rPc === "snapshotted") {
    reader =
      v.engineVer === v.rVer
        ? `Snapshotted (${outcomeLabel(v.rActs, v.rWell, v.rCfg, v.rVer)})`
        : "Snapshotted (version changed, must retry)";
  } else if (v.rPc === "done") {
    reader = `Served (${outcomeLabel(v.rResult.acts, v.rResult.well, v.rResult.cfg, v.rVer)})`;
  }

  const restore = {
    idle: "Idle",
    locked: "Holding sync lock",
    staged: "Staged and scrubbed private copy",
    done: "Done",
  }[v.wPc];

  const sync = {
    idle: "Idle",
    locked: "Holding sync lock",
    done: "Done",
  }[v.sPc];

  return { Reader: reader, Restore: restore, Sync: sync };
};

export const step = (action, from, to) => {
  switch (action) {
    case "ReaderStartMiss":
      return "request atomically snapshots cfg and version";
    case "ReaderSnapshotDb":
      return "request takes single-transaction WAL snapshot";
    case "ReaderVerifyAndStore":
      return "request verifies version unchanged, caches, and serves entry";
    case "ReaderRetryOnVersionChange":
      return "request sees version changed, discards, and retries";
    case "RestoreAcquire":
      return "restore acquires sync lock";
    case "RestoreStageAndScrub":
      return "restore stages backup, scrubs secrets, and migrates private copy";
    case "RestoreAtomicPublish":
      return "restore atomically swaps live DB, reloads cfg, bumps version, and releases lock";
    case "SyncAcquire":
      return "sync acquires sync lock";
    case "SyncAtomicSaveAndRelease":
      return "sync atomically commits activities and wellness, bumps version, and releases lock";
    case "Done":
      return null;
    default:
      return action;
  }
};
