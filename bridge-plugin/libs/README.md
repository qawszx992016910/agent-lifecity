# libs/

Compile-time dependencies of UFAgentBridge (scope `system` in `pom.xml`). They are not in the repo.
Copy these jars here before running `mvn package`:

| File | What |
|---|---|
| `UltimateFishing.jar` | the fishing plugin this bridge reads/writes (required) |
| `ForgePlugin.jar` | rod blueprints (optional at runtime) |
| `UniversalTitles.jar` | titles (optional at runtime) |
| `Vault.jar` | economy API (optional at runtime) |
