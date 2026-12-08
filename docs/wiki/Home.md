# Ymer documentation

![Ymer](../assets/logo-light.svg)

A self-hostable collaborative workspace and software Factory. This versioned
wiki mirrors the repository documentation; features are marked according to
their actual implementation status, not roadmap promises.

![Collaborative editor](../assets/screenshots/editor-comments.png)

## Guides

- [Installation](../../INSTALLATION.MD) — Linux, Windows, Docker, private Vultr.
- [Workspace and databases](Workspace.md) — documents, database views, exports and collaboration.
- [Local AI](Local-AI.md) — providers, named endpoints, probes and embeddings.
- [Factory](Factory.md) — briefs, architecture, agents, builds, delivery and releases.
- [Living Specs](Living-Specs.md) — proposals and review, future lineage and memory.
- [Roadmap](../engineering/next-product-wave.md) — upcoming blocks, lineage and memory.
- [Production operations](../production.md) — backup, restore, monitoring.
- [Release acceptance](../engineering/release-candidate.md) — verification gates.

Existing artwork and screenshots are maintained in [docs/assets](../assets).


## Publish to the GitHub Wiki

The GitHub Wiki is a separate Git repository. The files here are versioned with
the application and can be copied into an existing wiki checkout without
deleting unrelated pages or assets. The helper adds or updates a marked managed
section while preserving existing content and image references outside it:

```bash
git clone https://github.com/MKlolbullen/Ymer.wiki.git ../Ymer.wiki
python3 scripts/sync_wiki.py ../Ymer.wiki --ref main
git -C ../Ymer.wiki diff
# Review existing Home and managed pages before committing and pushing.
```

The script rewrites image links to the repository's existing raw assets and
repository documentation links to the selected merged source ref. It never
pushes or deletes files. The Wiki must be enabled and initialized in GitHub.
