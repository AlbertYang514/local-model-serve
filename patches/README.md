# Engine patches

The production Auto Profile runs a patched experimental tree. These patches are
relative to the pinned upstream source described in `third_party/README.md`.

Upstream **PR #26004 / 033df86b** is already present in that tree
(`save_slot_checkpoints` / `load_slot_checkpoints`, `SCKP` appendix, draft-state
test load). The patches below add the auto-profile state handover on top:

* `0001-server-auto-profile.patch` — restored-prefix continuation, refuse to
  truncate a recurrent state, keep checkpoints that are inside the divergence.
* `0002-context-state-api.patch` — `llama_state_seq_load_data`,
  `llama_reset_timings`, `llama_get_ctx_size`.
* `0003-llama-state-api.patch` — public declarations for the above.

The 1M profile itself does not require a model-architecture change. Production
keeps the previous engine as a rollback artifact; the patches are applied to the
experimental tree only.
