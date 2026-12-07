# Development Rules

| Branch | Rule | impulse | impulse-ee |
| --- | --- | --- | --- |
| feature | Run the [sync-upstream](https://github.com/eslupmi/impulse-ee/actions/workflows/sync-upstream.yml) workflow before starting work on a **feature** branch. Use workflow from: **develop**. Then merge the **Sync upstream** pull request (`upstream` → `develop`) that the workflow creates or updates, and only after that create the **feature** branch from `develop`. | | ✓ |
| feature | All **documentation** changes must be made as part of a feature, bug fix, or other related change. Documentation should not be updated independently from the change it describes. | ✓ | ✓ |
