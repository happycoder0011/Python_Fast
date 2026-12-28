# Allocators

- `baseline/allocator.c` wraps the existing object allocator, forwards all calls, and counts them.
- `arena/` and `custom/` are empty placeholders for future experiments.

Add a new allocator as `allocators/<name>/allocator.c` and reference `<name>` in an experiment variant. See the main README for the required interface.
