package com.mcagent.ufabridge;

import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import com.ultimatefishing.UltimateFishing;
import com.ultimatefishing.event.UFCatchEvent;
import com.ultimatefishing.manager.EventManager;
import com.ultimatefishing.model.CaughtFish;
import com.ultimatefishing.model.CustomRod;
import com.ultimatefishing.model.Fish;
import com.ultimatefishing.zone.CustomZone;
import org.bukkit.Bukkit;
import org.bukkit.ChatColor;
import org.bukkit.Material;
import org.bukkit.OfflinePlayer;
import org.bukkit.command.Command;
import org.bukkit.command.CommandSender;
import org.bukkit.entity.Player;
import org.bukkit.event.EventHandler;
import org.bukkit.event.EventPriority;
import org.bukkit.event.Listener;
import org.bukkit.inventory.ItemStack;
import org.bukkit.plugin.java.JavaPlugin;

import java.util.*;
import java.util.regex.Pattern;

/**
 * Console-only JSON bridge. Every reply is ONE line:
 *   {"ok":true,"data":...}   or   {"ok":false,"error":"code","detail":"..."}
 */
public class UFAgentBridge extends JavaPlugin implements Listener {

    private static final Gson GSON = new GsonBuilder().disableHtmlEscaping().create();
    private static final Pattern COLOR = Pattern.compile("(?i)&#[0-9a-f]{6}|&[0-9a-fk-or]|§[0-9a-fk-orx]");
    private static final Pattern PLAYER_NAME = Pattern.compile("^[A-Za-z0-9_]{1,16}$");
    private static final Pattern ID = Pattern.compile("^[a-z0-9_:\\-]{1,48}$");

    private UltimateFishing uf;
    private CatchLog catchLog;
    private ContestManager contests;
    private final Random random = new Random();
    private final FakePlayers fakes = new FakePlayers();
    private ContestDisplay display;

    @Override
    public void onEnable() {
        saveDefaultConfig();
        uf = (UltimateFishing) Bukkit.getPluginManager().getPlugin("UltimateFishing");
        catchLog = new CatchLog(getDataFolder(), getConfig().getInt("catch-log-size", 5000), getLogger());
        contests = new ContestManager(this, this::announceResult);
        display = new ContestDisplay(this, contests,
                id -> strip(uf.getConfigManager().getFishDisplayName(id)),
                getConfig().getString("broadcast-prefix", "&b[釣魚營運] &f"));
        Bukkit.getPluginManager().registerEvents(this, this);
        Bukkit.getPluginManager().registerEvents(display, this);
        // TEST-ONLY: simulated players catch fish at their configured rate (checked once per second)
        Bukkit.getScheduler().runTaskTimer(this, () -> {
            if (!debugAllowed()) return;
            for (FakePlayers.Fake f : fakes.all()) {
                if (f.catchesPerMinute > 0 && random.nextDouble() < f.catchesPerMinute / 60.0) fakeCatch(f, 1, 0);
            }
        }, 20L, 20L);
        getLogger().info("UFAgentBridge ready (console/RCON only).");
    }

    // ───────────────────────── catch listener ─────────────────────────

    @EventHandler(priority = EventPriority.MONITOR)
    public void onCatch(UFCatchEvent e) {
        double length = -1;
        if (!e.isSpecialItem() && e.getCaughtItem() != null) {
            length = uf.getFishManager().getFishLength(e.getCaughtItem());
        }
        CatchLog.Entry entry = new CatchLog.Entry(System.currentTimeMillis(), e.getPlayer().getName(),
                e.getPlayer().getUniqueId().toString(), e.getFishId(), e.getGrade(),
                Math.round(length * 10) / 10.0, e.getZone(), e.isSpecialItem(), false);
        catchLog.add(entry);
        contests.onCatch(entry);
    }

    // ───────────────────────── command entry ─────────────────────────

    @Override
    public boolean onCommand(CommandSender sender, Command cmd, String label, String[] args) {
        if (sender instanceof Player) {
            sender.sendMessage(ChatColor.RED + "/ufa is console / RCON only.");
            return true;
        }
        Object reply;
        try {
            reply = dispatch(args);
        } catch (BridgeError be) {
            reply = err(be.code, be.detail);
        } catch (Exception ex) {
            getLogger().warning("ufa error: " + ex);
            reply = err("internal_error", ex.getClass().getSimpleName() + ": " + ex.getMessage());
        }
        sender.sendMessage(GSON.toJson(reply));
        return true;
    }

    private Object dispatch(String[] a) {
        if (a.length == 0) throw new BridgeError("bad_args", "missing subcommand");
        return switch (a[0].toLowerCase(Locale.ROOT)) {
            case "ping" -> ok(ping());
            case "fishsummary" -> ok(fishSummary());
            case "online" -> ok(online());
            case "stats" -> ok(stats(need(a, 1, "player")));
            case "catches" -> ok(catches(intArg(a, 1, 1, 10080, 60), a.length > 2 ? a[2] : null));
            case "pace" -> ok(pace(need(a, 1, "player"), intArg(a, 2, 60, 10080, 10080),
                    a.length > 3 ? Long.parseLong(a[3]) : 0L, a.length > 4 ? Long.parseLong(a[4]) : 0L));
            case "top" -> ok(top(need(a, 1, "kind"), intArg(a, 2, 1, 50, 10)));
            case "fishlist" -> ok(fishList());
            case "events" -> ok(events());
            case "contest" -> contest(a);
            case "inv" -> ok(inv(need(a, 1, "player"), need(a, 2, "item")));
            case "boost" -> ok(boost(need(a, 1, "kind"), doubleArg(a, 2), intArg(a, 3, 1, 1440, 0)));
            case "give" -> ok(give(need(a, 1, "player"), need(a, 2, "item"), intArg(a, 3, 1, 10_000, 1)));
            case "rewards" -> ok(rewardCatalog());
            case "title" -> ok(giveTitle(need(a, 1, "player"), need(a, 2, "title_id")));
            case "hastitle" -> ok(hasTitle(need(a, 1, "player"), need(a, 2, "title_id")));
            case "money" -> ok(money(need(a, 1, "player"), doubleArg(a, 2)));
            case "balance" -> ok(balance(need(a, 1, "player")));
            case "tell" -> ok(tell(need(a, 1, "player"), String.join(" ", Arrays.copyOfRange(a, 2, a.length))));
            case "say" -> ok(say(String.join(" ", Arrays.copyOfRange(a, 1, a.length))));
            case "debug" -> ok(debug(a));
            default -> throw new BridgeError("unknown_subcommand", a[0]);
        };
    }

    // ───────────────────────── read ─────────────────────────

    private List<Map<String, Object>> online() {
        List<Map<String, Object>> out = new ArrayList<>();
        for (Player p : Bukkit.getOnlinePlayers()) {
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("player", p.getName());
            m.put("level", uf.getLevelManager().getLevel(p));
            m.put("fish_total", uf.getLevelManager().getFishCount(p));
            m.put("fish_today", uf.getLevelManager().getFishDaily(p.getUniqueId()));
            CustomZone z = uf.getZoneManager().getZoneAt(p.getLocation());
            m.put("zone", z == null ? null : z.getName());
            m.put("world", p.getWorld().getName());
            out.add(m);
        }
        if (debugAllowed()) {
            for (FakePlayers.Fake f : fakes.all()) {
                Map<String, Object> m = new LinkedHashMap<>();
                m.put("player", f.name);
                m.put("level", f.level);
                m.put("fish_total", f.fishTotal);
                m.put("fish_today", f.fishToday);
                m.put("zone", f.zone);
                m.put("world", "world");
                out.add(m);
            }
        }
        return out;
    }

    private boolean debugAllowed() { return getConfig().getBoolean("allow-debug", false); }

    /** Simulated player by name, or null (always null when debug is off). */
    private FakePlayers.Fake fake(String name) { return debugAllowed() ? fakes.get(name) : null; }

    private Map<String, Object> stats(String name) {
        checkName(name);
        FakePlayers.Fake fk = fake(name);
        if (fk != null) {
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("player", fk.name);
            m.put("online", true);
            m.put("level", fk.level);
            m.put("fish_total", fk.fishTotal);
            m.put("fish_today", fk.fishToday);
            m.put("fish_week", fk.fishTotal);
            m.put("species_counts", fk.species);
            m.put("catches_last_60m", catchLog.since(60).stream().filter(e -> e.player().equalsIgnoreCase(name)).count());
            return m;
        }
        Player online = Bukkit.getPlayerExact(name);
        UUID uuid;
        if (online != null) {
            uuid = online.getUniqueId();
        } else {
            OfflinePlayer op = Bukkit.getOfflinePlayerIfCached(name);
            if (op == null) throw new BridgeError("player_not_found", name);
            uuid = op.getUniqueId();
        }
        var lm = uf.getLevelManager();
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("player", name);
        m.put("online", online != null);
        m.put("level", lm.getLevel(uuid));
        m.put("fish_total", lm.getFishCount(uuid));
        m.put("fish_today", lm.getFishDaily(uuid));
        m.put("fish_week", lm.getFishWeekly(uuid));
        Map<String, Integer> species = new TreeMap<>();
        for (String id : uf.getFishManager().getFishRegistry().keySet()) {
            int c = uf.getRecordManager().getCount(uuid, id);
            if (c > 0) species.put(id, c);
        }
        m.put("species_counts", species);
        if (online != null) m.put("best_lengths", uf.getRecordManager().getAllRecords(online));
        m.put("catches_last_60m", catchLog.since(60).stream().filter(e -> e.player().equalsIgnoreCase(name)).count());
        return m;
    }

    private Map<String, Object> ping() {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("pong", true);
        m.put("time", System.currentTimeMillis());
        var w = Bukkit.getWorlds().get(0);
        long t = w.getTime();
        m.put("world_time", t);
        m.put("is_day", t < 12300 || t > 23850);
        m.put("online_count", Bukkit.getOnlinePlayers().size());
        return m;
    }

    /** Per fish across ALL players: total caught, last catch seen by the bridge, world record. Rarest first. */
    private List<Map<String, Object>> fishSummary() {
        Map<String, Long> lastSeen = new HashMap<>();
        for (CatchLog.Entry e : catchLog.since(525_600)) {
            if (e.fishId() != null) lastSeen.merge(e.fishId(), e.ts(), Math::max);
        }
        OfflinePlayer[] players = Bukkit.getOfflinePlayers();
        List<Map<String, Object>> out = new ArrayList<>();
        for (Fish f : uf.getFishManager().getFishRegistry().values()) {
            int total = 0;
            for (OfflinePlayer op : players) total += uf.getRecordManager().getCount(op.getUniqueId(), f.getId());
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("id", f.getId());
            m.put("name", strip(uf.getConfigManager().getFishDisplayName(f.getId())));
            m.put("grade", f.getGrade().name());
            m.put("caught_total", total);
            m.put("last_caught_ts", lastSeen.get(f.getId()));
            var wr = uf.getWorldRecordManager().getRecord(f.getId());
            m.put("world_record", wr == null ? null : Map.of("length", wr.length(), "player", wr.playerName(), "date", wr.date()));
            out.add(m);
        }
        out.sort(Comparator.comparingInt(x -> (Integer) x.get("caught_total")));
        return out;
    }

    /**
     * A player's OWN normal fishing speed: median gap between consecutive catches while actively
     * fishing (gaps over 5 minutes = a break, ignored), excluding [exFrom, exTo] (the contest itself).
     * Gear, titles and buffs are already baked into this number, so a fast but legit player is
     * compared with himself, not with slower players.
     */
    private Map<String, Object> pace(String player, int minutes, long exFrom, long exTo) {
        checkName(player);
        List<Long> ts = catchLog.since(minutes).stream()
                .filter(e -> e.player().equalsIgnoreCase(player))
                .map(CatchLog.Entry::ts)
                .filter(t -> exTo <= exFrom || t < exFrom || t > exTo)
                .sorted().toList();
        List<Long> gaps = new ArrayList<>();
        for (int i = 1; i < ts.size(); i++) {
            long g = ts.get(i) - ts.get(i - 1);
            if (g > 0 && g <= 300_000) gaps.add(g);
        }
        Collections.sort(gaps);
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("player", player);
        m.put("window_minutes", minutes);
        m.put("samples", gaps.size());
        if (gaps.isEmpty()) {
            m.put("per_minute", null);
        } else {
            double median = gaps.get(gaps.size() / 2) / 1000.0;
            m.put("median_gap_seconds", Math.round(median * 10) / 10.0);
            m.put("per_minute", Math.round(60.0 / median * 100) / 100.0);
        }
        return m;
    }

    private Map<String, Object> catches(int minutes, String playerFilter) {
        List<CatchLog.Entry> list = catchLog.since(minutes);
        if (playerFilter != null) {
            checkName(playerFilter);
            list = list.stream().filter(e -> e.player().equalsIgnoreCase(playerFilter)).toList();
        }
        Map<String, Map<String, Object>> perPlayer = new TreeMap<>();
        Map<String, Integer> perFish = new TreeMap<>();
        for (CatchLog.Entry e : list) {
            Map<String, Object> pp = perPlayer.computeIfAbsent(e.player(), k -> {
                Map<String, Object> x = new LinkedHashMap<>();
                x.put("count", 0);
                x.put("grades", new TreeMap<String, Integer>());
                x.put("first_ts", e.ts());
                return x;
            });
            pp.put("count", (Integer) pp.get("count") + 1);
            pp.put("first_ts", Math.min((Long) pp.get("first_ts"), e.ts()));
            pp.put("last_ts", Math.max((Long) pp.getOrDefault("last_ts", 0L), e.ts()));
            @SuppressWarnings("unchecked") Map<String, Integer> g = (Map<String, Integer>) pp.get("grades");
            g.merge(e.grade() == null ? "SPECIAL" : e.grade(), 1, Integer::sum);
            if (e.fishId() != null) perFish.merge(e.fishId(), 1, Integer::sum);
        }
        for (Map<String, Object> pp : perPlayer.values()) {
            pp.put("per_minute", Math.round((Integer) pp.get("count") * 100.0 / minutes) / 100.0);
        }
        List<Map<String, Object>> recent = new ArrayList<>();
        for (int i = Math.max(0, list.size() - 15); i < list.size(); i++) {
            CatchLog.Entry e = list.get(i);
            Map<String, Object> r = new LinkedHashMap<>();
            r.put("ts", e.ts());
            r.put("player", e.player());
            r.put("fish", e.fishId());
            r.put("grade", e.grade());
            r.put("length", e.length());
            r.put("zone", e.zone());
            recent.add(r);
        }
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("window_minutes", minutes);
        m.put("total", list.size());
        m.put("per_player", perPlayer);
        m.put("per_fish", perFish);
        m.put("recent", recent);
        return m;
    }

    private List<Map<String, Object>> top(String kind, int n) {
        var lm = uf.getLevelManager();
        List<Map.Entry<UUID, Integer>> list = switch (kind.toLowerCase(Locale.ROOT)) {
            case "level" -> lm.getLevelTop(n);
            case "fish" -> lm.getFishTop(n);
            case "daily" -> lm.getFishDailyTop(n);
            case "weekly" -> lm.getFishWeeklyTop(n);
            default -> throw new BridgeError("bad_args", "kind must be level|fish|daily|weekly");
        };
        List<Map<String, Object>> out = new ArrayList<>();
        int rank = 1;
        for (var en : list) {
            String nm = Bukkit.getOfflinePlayer(en.getKey()).getName();
            out.add(Map.of("rank", rank++, "player", nm == null ? en.getKey().toString() : nm, "value", en.getValue()));
        }
        return out;
    }

    private List<Map<String, Object>> fishList() {
        List<Map<String, Object>> out = new ArrayList<>();
        for (Fish f : uf.getFishManager().getFishRegistry().values()) {
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("id", f.getId());
            m.put("name", strip(uf.getConfigManager().getFishDisplayName(f.getId())));
            m.put("grade", f.getGrade().name());
            m.put("min_length", f.getMinLength());
            m.put("max_length", f.getMaxLength());
            m.put("time", f.getTimeRestriction() == null ? "ANY" : f.getTimeRestriction().name());
            m.put("biomes", f.getAllowedBiomes());
            List<String> zones = new ArrayList<>();
            for (CustomZone z : uf.getZoneManager().getZones().values()) {
                if (z.getEnabledFish() != null && z.getEnabledFish().contains(f.getId())) {
                    zones.add(z.getName() + "(Lv" + z.getRequiredLevel() + (z.isOpen() ? "" : ",closed") + ")");
                }
            }
            m.put("zones", zones);
            out.add(m);
        }
        out.sort(Comparator.comparing(x -> ContestManager.GRADE_POINTS.getOrDefault((String) x.get("grade"), 0)));
        return out;
    }

    private List<Map<String, Object>> events() {
        List<Map<String, Object>> out = new ArrayList<>();
        for (EventManager.ActiveEvent e : uf.getEventManager().getActiveEvents()) {
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("id", e.id);
            m.put("type", e.type.name());
            m.put("biome", e.biome);
            m.put("multiplier", e.multiplier);
            m.put("remaining_seconds", Math.max(0, (e.expiresAt - System.currentTimeMillis()) / 1000));
            out.add(m);
        }
        return out;
    }

    private Map<String, Object> inv(String name, String item) {
        checkName(name);
        FakePlayers.Fake fk = fake(name);
        if (fk != null) {
            int max = validateItem(item);
            String key = item.toLowerCase(Locale.ROOT);
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("player", fk.name);
            m.put("item", item);
            m.put("count", fk.inventory.getOrDefault(key, 0));
            m.put("capacity", FakePlayers.capacity(fk, max));
            return m;
        }
        Player p = Bukkit.getPlayerExact(name);
        if (p == null) throw new BridgeError("player_offline", name);
        ItemStack proto = resolveItem(item, 1, p);
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("player", p.getName());
        m.put("item", item);
        m.put("count", countSimilar(p, proto));
        m.put("capacity", capacityFor(p, proto));
        m.put("free_slots", (int) Arrays.stream(p.getInventory().getStorageContents())
                .filter(s -> s == null || s.getType().isAir()).count());
        return m;
    }

    // ───────────────────────── contest ─────────────────────────

    private Object contest(String[] a) {
        String sub = need(a, 1, "start|end|status");
        switch (sub.toLowerCase(Locale.ROOT)) {
            case "status" -> {
                Map<String, Object> m = new LinkedHashMap<>();
                m.put("current", contestJson(contests.current()));
                m.put("last", contestJson(contests.last()));
                return ok(m);
            }
            case "start" -> {
                if (contests.current() != null) throw new BridgeError("contest_already_running", "id " + contests.current().id);
                String type = need(a, 2, "count|length|rare|first").toLowerCase(Locale.ROOT);
                if (!Set.of("count", "length", "rare", "first").contains(type)) throw new BridgeError("bad_args", "type must be count|length|rare|first");
                int max = getConfig().getInt("limits.max-contest-minutes", 60);
                int minutes = intArg(a, 3, 1, max, 0);
                String fish = a.length > 4 ? a[4].toLowerCase(Locale.ROOT) : null;
                if (fish != null && uf.getFishManager().getFish(fish) == null) throw new BridgeError("fish_not_found", fish);
                if ((type.equals("length") || type.equals("first")) && fish == null) throw new BridgeError("bad_args", type + " contest needs a fish id");
                var c = contests.start(type, minutes, fish);
                display.onStart(c);
                return ok(contestJson(c));
            }
            case "end" -> {
                var c = contests.end();
                if (c == null) throw new BridgeError("no_contest_running", "");
                announceResult();
                return ok(contestJson(c));
            }
            default -> throw new BridgeError("bad_args", "contest start|end|status");
        }
    }

    private Map<String, Object> contestJson(ContestManager.Contest c) {
        if (c == null) return null;
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("id", c.id);
        m.put("type", c.type);
        m.put("fish", c.fish);
        m.put("active", c.active);
        m.put("start_ts", c.startTs);
        m.put("end_ts", c.endTs);
        m.put("remaining_seconds", c.active ? Math.max(0, (c.endTs - System.currentTimeMillis()) / 1000) : 0);
        m.put("ranking", ContestManager.ranking(c));
        return m;
    }

    private void announceResult() {
        display.onEnd(contests.last());
    }

    @Override
    public void onDisable() {
        if (display != null) display.shutdown();
    }

    // ───────────────────────── write ─────────────────────────

    private Map<String, Object> boost(String kind, double mult, int minutes) {
        double maxMult = getConfig().getDouble("limits.max-boost-multiplier", 2.0);
        int maxMin = getConfig().getInt("limits.max-boost-minutes", 60);
        if (mult <= 1.0 || mult > maxMult) throw new BridgeError("limit_exceeded", "multiplier must be in (1, " + maxMult + "]");
        if (minutes < 1 || minutes > maxMin) throw new BridgeError("limit_exceeded", "minutes must be 1.." + maxMin);
        EventManager.EventType type = switch (kind.toLowerCase(Locale.ROOT)) {
            case "exp" -> EventManager.EventType.EXP_GLOBAL;
            case "sell" -> EventManager.EventType.SELL_GLOBAL;
            default -> throw new BridgeError("bad_args", "kind must be exp|sell");
        };
        int id = uf.getEventManager().startEvent(type, null, mult, minutes * 60_000L);
        return Map.of("event_id", id, "type", type.name(), "multiplier", mult, "minutes", minutes);
    }

    private Map<String, Object> give(String name, String item, int amount) {
        checkName(name);
        int max = getConfig().getInt("limits.max-give-amount", 64);
        if (amount > max) throw new BridgeError("limit_exceeded", "amount > " + max);
        FakePlayers.Fake fk = fake(name);
        if (fk != null) {
            int stack = validateItem(item);
            String key = item.toLowerCase(Locale.ROOT);
            int before = fk.inventory.getOrDefault(key, 0);
            int cap = FakePlayers.capacity(fk, stack);
            if (cap < amount) throw new BridgeError("inventory_full", "capacity " + cap + " < " + amount);
            fk.inventory.merge(key, amount, Integer::sum);
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("player", fk.name);
            m.put("item", item);
            m.put("amount", amount);
            m.put("count_before", before);
            m.put("count_after", fk.inventory.get(key));
            return m;
        }
        Player p = Bukkit.getPlayerExact(name);
        if (p == null) throw new BridgeError("player_offline", name);
        ItemStack proto = resolveItem(item, 1, p);
        int before = countSimilar(p, proto);
        int cap = capacityFor(p, proto);
        if (cap < amount) throw new BridgeError("inventory_full", "capacity " + cap + " < " + amount);
        int left = amount;
        while (left > 0) {
            int n = Math.min(left, proto.getMaxStackSize());
            ItemStack s = resolveItem(item, n, p);
            var overflow = p.getInventory().addItem(s);
            if (!overflow.isEmpty()) throw new BridgeError("inventory_full", "overflow during give");
            left -= n;
        }
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("player", p.getName());
        m.put("item", item);
        m.put("amount", amount);
        m.put("count_before", before);
        m.put("count_after", countSimilar(p, proto));
        return m;
    }

    // ───────────────────────── rewards: catalog / titles / money ─────────────────────────

    private Map<String, Object> rewardCatalog() {
        Map<String, Object> m = new LinkedHashMap<>();
        Map<String, String> titles = new TreeMap<>();
        uf.getTitleManager().getAllTitleNames().forEach((id, name) -> titles.put(id, strip(name)));
        m.put("titles", titles);
        List<Map<String, Object>> specials = new ArrayList<>();
        for (var si : uf.getSpecialItemManager().getRegistry().values()) {
            specials.add(Map.of("id", "special:" + si.getId(), "name", strip(si.getDisplayName())));
        }
        m.put("special_items", specials);
        m.put("blueprints", OptionalHooks.enabled("ForgePlugin") ? OptionalHooks.blueprints() : List.of());
        List<Map<String, Object>> rods = new ArrayList<>();
        for (CustomRod r : uf.getRodManager().getRodRegistry().values()) {
            rods.add(Map.of("id", "rod:" + r.getId(), "name", strip(r.getDisplayName())));
        }
        m.put("rods", rods);
        m.put("money_available", OptionalHooks.enabled("Vault") && OptionalHooks.economy() != null);
        m.put("vanilla_items", "any material id, e.g. diamond, emerald");
        return m;
    }

    private UUID uuidOf(String name) {
        checkName(name);
        Player p = Bukkit.getPlayerExact(name);
        if (p != null) return p.getUniqueId();
        OfflinePlayer op = Bukkit.getOfflinePlayerIfCached(name);
        if (op == null) throw new BridgeError("player_not_found", name);
        return op.getUniqueId();
    }

    /** Private message to ONE player (e.g. "your inventory is full, make room to receive your prize"). */
    private Map<String, Object> tell(String name, String msg) {
        checkName(name);
        int max = getConfig().getInt("limits.max-say-length", 120);
        if (msg.isBlank() || msg.length() > max) throw new BridgeError("limit_exceeded", "message length 1.." + max);
        Player p = Bukkit.getPlayerExact(name);
        if (p == null) {
            if (fake(name) != null) return Map.of("player", name, "delivered", true, "simulated", true);
            throw new BridgeError("player_offline", name);
        }
        p.sendMessage(ChatColor.translateAlternateColorCodes('&', getConfig().getString("broadcast-prefix", "&b[釣魚營運] &f")) + msg);
        return Map.of("player", p.getName(), "delivered", true);
    }

    private Map<String, Object> giveTitle(String name, String titleId) {
        if (!OptionalHooks.enabled("UniversalTitles")) throw new BridgeError("plugin_missing", "UniversalTitles");
        if (!uf.getTitleManager().getAllTitleNames().containsKey(titleId)) throw new BridgeError("title_not_found", titleId);
        FakePlayers.Fake fk = fake(name);
        if (fk != null) {
            boolean had = !fk.titles.add(titleId);
            return Map.of("player", fk.name, "title", titleId, "already_had", had, "has_after", true);
        }
        UUID uuid = uuidOf(name);
        boolean before = OptionalHooks.hasTitle(uuid, titleId);
        Player online = Bukkit.getPlayer(uuid);
        if (online != null) uf.getTitleManager().unlock(online, titleId); // shows the in-game unlock message
        else OptionalHooks.unlockTitle(uuid, titleId);
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("player", name);
        m.put("title", titleId);
        m.put("already_had", before);
        m.put("has_after", OptionalHooks.hasTitle(uuid, titleId));
        return m;
    }

    private Map<String, Object> hasTitle(String name, String titleId) {
        if (!OptionalHooks.enabled("UniversalTitles")) throw new BridgeError("plugin_missing", "UniversalTitles");
        FakePlayers.Fake fk = fake(name);
        if (fk != null) return Map.of("player", fk.name, "title", titleId, "has", fk.titles.contains(titleId));
        return Map.of("player", name, "title", titleId, "has", OptionalHooks.hasTitle(uuidOf(name), titleId));
    }

    private Map<String, Object> money(String name, double amount) {
        if (!OptionalHooks.enabled("Vault") || OptionalHooks.economy() == null) throw new BridgeError("plugin_missing", "Vault economy");
        double max = getConfig().getDouble("limits.max-money-per-give", 100000);
        if (amount <= 0) throw new BridgeError("bad_args", "amount must be > 0 (deposit only)");
        if (amount > max) throw new BridgeError("limit_exceeded", "amount > " + max);
        FakePlayers.Fake fk = fake(name);
        if (fk != null) {
            double before = fk.balance;
            fk.balance += amount;
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("player", fk.name);
            m.put("amount", amount);
            m.put("balance_before", before);
            m.put("balance_after", fk.balance);
            return m;
        }
        OfflinePlayer op = Bukkit.getOfflinePlayer(uuidOf(name));
        double before = OptionalHooks.balance(op);
        String error = OptionalHooks.deposit(op, amount);
        if (error != null) throw new BridgeError("economy_error", error);
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("player", name);
        m.put("amount", amount);
        m.put("balance_before", before);
        m.put("balance_after", OptionalHooks.balance(op));
        return m;
    }

    private Map<String, Object> balance(String name) {
        if (!OptionalHooks.enabled("Vault") || OptionalHooks.economy() == null) throw new BridgeError("plugin_missing", "Vault economy");
        FakePlayers.Fake fk = fake(name);
        if (fk != null) return Map.of("player", fk.name, "balance", fk.balance);
        return Map.of("player", name, "balance", OptionalHooks.balance(Bukkit.getOfflinePlayer(uuidOf(name))));
    }

    private Map<String, Object> say(String msg) {
        msg = msg.trim();
        int max = getConfig().getInt("limits.max-say-length", 120);
        if (msg.isEmpty()) throw new BridgeError("bad_args", "empty message");
        if (msg.length() > max) throw new BridgeError("limit_exceeded", "message longer than " + max);
        broadcast(strip(msg));
        return Map.of("sent", true, "recipients", Bukkit.getOnlinePlayers().size());
    }

    private void broadcast(String msg) {
        String prefix = getConfig().getString("broadcast-prefix", "&b[釣魚營運] &f");
        Bukkit.broadcastMessage(ChatColor.translateAlternateColorCodes('&', prefix) + msg);
    }

    // ───────────────────────── test-only ─────────────────────────

    private Map<String, Object> debug(String[] a) {
        if (!debugAllowed()) throw new BridgeError("debug_disabled", "");
        String sub = need(a, 1, "inject|fake").toLowerCase(Locale.ROOT);
        if (sub.equals("fake")) return debugFake(a);
        // /ufa debug inject <player> <count> [minutes]
        if (!"inject".equals(sub)) throw new BridgeError("bad_args", "debug inject|fake");
        String name = need(a, 2, "player");
        checkName(name);
        int count = intArg(a, 3, 1, 500, 0);
        int minutes = intArg(a, 4, 1, 120, 10);
        List<Fish> commons = uf.getFishManager().getFishRegistry().values().stream()
                .filter(f -> f.getGrade() == Fish.Grade.COMMON).toList();
        if (commons.isEmpty()) commons = new ArrayList<>(uf.getFishManager().getFishRegistry().values());
        long now = System.currentTimeMillis();
        OfflinePlayer op = Bukkit.getOfflinePlayer(name);
        for (int i = 0; i < count; i++) {
            Fish f = commons.get(random.nextInt(commons.size()));
            long ts = now - (long) (random.nextDouble() * minutes * 60_000L);
            double len = f.getMinLength() + random.nextDouble() * (f.getMaxLength() - f.getMinLength());
            CatchLog.Entry e = new CatchLog.Entry(ts, name, op.getUniqueId().toString(), f.getId(),
                    f.getGrade().name(), Math.round(len * 10) / 10.0, null, false, true);
            catchLog.add(e);
            contests.onCatch(e);
        }
        return Map.of("injected", count, "player", name, "minutes", minutes);
    }

    /**
     * /ufa debug fake add <name> <level> [zone]
     * /ufa debug fake rate <name> <catches_per_minute>   (0 = stop)
     * /ufa debug fake catch <name> <count> [fish_id]
     * /ufa debug fake fill <name>                         (fill virtual inventory -> inventory_full tests)
     * /ufa debug fake remove <name> | clear | list
     */
    private Map<String, Object> debugFake(String[] a) {
        String op = need(a, 2, "add|rate|catch|fill|remove|clear|list").toLowerCase(Locale.ROOT);
        switch (op) {
            case "list" -> {
                List<Map<String, Object>> out = new ArrayList<>();
                for (FakePlayers.Fake f : fakes.all()) {
                    Map<String, Object> m = new LinkedHashMap<>();
                    m.put("player", f.name);
                    m.put("level", f.level);
                    m.put("zone", f.zone);
                    m.put("rate", f.catchesPerMinute);
                    m.put("fish_total", f.fishTotal);
                    m.put("inventory", f.inventory);
                    m.put("balance", f.balance);
                    m.put("titles", f.titles);
                    out.add(m);
                }
                return Map.of("simulated_players", out);
            }
            case "clear" -> { fakes.clear(); return Map.of("cleared", true); }
            default -> { }
        }
        String name = need(a, 3, "name");
        checkName(name);
        if (Bukkit.getPlayerExact(name) != null) throw new BridgeError("bad_args", "a real player has this name");
        switch (op) {
            case "add" -> {
                int level = intArg(a, 4, 0, 200, 10);
                String zone = a.length > 5 ? a[5] : null;
                if (zone != null && !uf.getZoneManager().getZones().containsKey(zone)) throw new BridgeError("zone_not_found", zone);
                FakePlayers.Fake f = fakes.add(name, level, zone);
                return Map.of("added", f.name, "level", f.level, "zone", String.valueOf(f.zone));
            }
            case "remove" -> { return Map.of("removed", fakes.remove(name)); }
            case "rate" -> {
                FakePlayers.Fake f = needFake(name);
                f.catchesPerMinute = Math.max(0, doubleArg(a, 4));
                return Map.of("player", f.name, "rate", f.catchesPerMinute);
            }
            case "catch" -> {
                FakePlayers.Fake f = needFake(name);
                int count = intArg(a, 4, 1, 500, 1);
                String fishId = a.length > 5 ? a[5].toLowerCase(Locale.ROOT) : null;
                if (fishId != null && uf.getFishManager().getFish(fishId) == null) throw new BridgeError("fish_not_found", fishId);
                for (int i = 0; i < count; i++) fakeCatch(f, 1, 0, fishId);
                return Map.of("player", f.name, "caught", count, "fish", String.valueOf(fishId));
            }
            case "fill" -> {
                FakePlayers.Fake f = needFake(name);
                f.inventory.put("stone", 36 * 64);
                return Map.of("player", f.name, "inventory_full", true);
            }
            default -> throw new BridgeError("bad_args", "fake add|rate|catch|fill|remove|clear|list");
        }
    }

    private FakePlayers.Fake needFake(String name) {
        FakePlayers.Fake f = fakes.get(name);
        if (f == null) throw new BridgeError("player_not_found", name + " (not a simulated player)");
        return f;
    }

    private void fakeCatch(FakePlayers.Fake f, int n, long agoMs) { fakeCatch(f, n, agoMs, null); }

    /** One simulated catch: picks a fish the player could really catch in their zone. */
    private void fakeCatch(FakePlayers.Fake f, int n, long agoMs, String fishId) {
        List<Fish> pool = new ArrayList<>();
        if (fishId != null) {
            pool.add(uf.getFishManager().getFish(fishId));
        } else if (f.zone != null && uf.getZoneManager().getZones().get(f.zone) != null) {
            for (String id : uf.getZoneManager().getZones().get(f.zone).getEnabledFish()) {
                Fish fish = uf.getFishManager().getFish(id);
                if (fish != null) pool.add(fish);
            }
        }
        if (pool.isEmpty()) {
            pool = uf.getFishManager().getFishRegistry().values().stream()
                    .filter(x -> x.getGrade() == Fish.Grade.COMMON).toList();
        }
        for (int i = 0; i < n; i++) {
            Fish fish = pool.get(random.nextInt(pool.size()));
            double len = fish.getMinLength() + random.nextDouble() * (fish.getMaxLength() - fish.getMinLength());
            CatchLog.Entry e = new CatchLog.Entry(System.currentTimeMillis() - agoMs, f.name, f.uuid.toString(),
                    fish.getId(), fish.getGrade().name(), Math.round(len * 10) / 10.0, f.zone, false, true);
            f.fishTotal++;
            f.fishToday++;
            f.species.merge(fish.getId(), 1, Integer::sum);
            catchLog.add(e);
            contests.onCatch(e);
        }
    }

    /** Checks an item id exists; returns its max stack size. */
    private int validateItem(String item) {
        String it = item.toLowerCase(Locale.ROOT);
        if (!ID.matcher(it).matches()) throw new BridgeError("bad_args", "invalid item id");
        if (it.startsWith("fish:")) {
            if (uf.getFishManager().getFish(it.substring(5)) == null) throw new BridgeError("item_not_found", it);
            return 64;
        }
        if (it.startsWith("rod:")) {
            if (uf.getRodManager().getRod(it.substring(4)) == null) throw new BridgeError("item_not_found", it);
            return 1;
        }
        if (it.startsWith("special:")) {
            if (uf.getSpecialItemManager().getItem(it.substring(8)) == null) throw new BridgeError("item_not_found", it);
            return 64;
        }
        if (it.startsWith("blueprint:")) {
            if (!OptionalHooks.enabled("ForgePlugin")) throw new BridgeError("plugin_missing", "ForgePlugin");
            ItemStack s = OptionalHooks.blueprint(it.substring(10));
            if (s == null) throw new BridgeError("item_not_found", it);
            return s.getMaxStackSize();
        }
        Material m = Material.matchMaterial(it);
        if (m == null || !m.isItem() || m.isAir()) throw new BridgeError("item_not_found", it);
        return m.getMaxStackSize();
    }

    // ───────────────────────── helpers ─────────────────────────

    /** item: vanilla material (diamond) | fish:<id> | rod:<id> */
    private ItemStack resolveItem(String item, int amount, Player p) {
        String it = item.toLowerCase(Locale.ROOT);
        if (!ID.matcher(it).matches()) throw new BridgeError("bad_args", "invalid item id");
        if (it.startsWith("fish:")) {
            Fish f = uf.getFishManager().getFish(it.substring(5));
            if (f == null) throw new BridgeError("item_not_found", it);
            CaughtFish cf = new CaughtFish(f, (f.getMinLength() + f.getMaxLength()) / 2, "medium");
            ItemStack s = uf.getFishManager().toItemStack(cf, p);
            s.setAmount(amount);
            return s;
        }
        if (it.startsWith("special:")) {
            var si = uf.getSpecialItemManager().getItem(it.substring(8));
            if (si == null) throw new BridgeError("item_not_found", it);
            ItemStack s = uf.getSpecialItemManager().toItemStack(si);
            s.setAmount(amount);
            return s;
        }
        if (it.startsWith("blueprint:")) {
            if (!OptionalHooks.enabled("ForgePlugin")) throw new BridgeError("plugin_missing", "ForgePlugin");
            ItemStack s = OptionalHooks.blueprint(it.substring(10));
            if (s == null) throw new BridgeError("item_not_found", it);
            s.setAmount(amount);
            return s;
        }
        if (it.startsWith("rod:")) {
            CustomRod r = uf.getRodManager().getRod(it.substring(4));
            if (r == null) throw new BridgeError("item_not_found", it);
            ItemStack s = uf.getRodManager().toItemStack(r);
            s.setAmount(amount);
            return s;
        }
        Material m = Material.matchMaterial(it);
        if (m == null || !m.isItem() || m.isAir()) throw new BridgeError("item_not_found", it);
        return new ItemStack(m, amount);
    }

    private static int countSimilar(Player p, ItemStack proto) {
        int n = 0;
        for (ItemStack s : p.getInventory().getStorageContents()) if (s != null && s.isSimilar(proto)) n += s.getAmount();
        return n;
    }

    private static int capacityFor(Player p, ItemStack proto) {
        int cap = 0;
        int max = proto.getMaxStackSize();
        for (ItemStack s : p.getInventory().getStorageContents()) {
            if (s == null || s.getType().isAir()) cap += max;
            else if (s.isSimilar(proto)) cap += Math.max(0, max - s.getAmount());
        }
        return cap;
    }

    private static String strip(String s) {
        return s == null ? null : COLOR.matcher(s).replaceAll("");
    }

    private static void checkName(String name) {
        if (!PLAYER_NAME.matcher(name).matches()) throw new BridgeError("bad_args", "invalid player name");
    }

    private static String need(String[] a, int i, String what) {
        if (a.length <= i) throw new BridgeError("bad_args", "missing " + what);
        return a[i];
    }

    private static int intArg(String[] a, int i, int min, int max, int def) {
        if (a.length <= i) {
            if (def == 0) throw new BridgeError("bad_args", "missing number at position " + i);
            return def;
        }
        try {
            int v = Integer.parseInt(a[i]);
            if (v < min || v > max) throw new BridgeError("limit_exceeded", "value must be " + min + ".." + max);
            return v;
        } catch (NumberFormatException e) {
            throw new BridgeError("bad_args", "not a number: " + a[i]);
        }
    }

    private static double doubleArg(String[] a, int i) {
        try {
            return Double.parseDouble(need(a, i, "number"));
        } catch (NumberFormatException e) {
            throw new BridgeError("bad_args", "not a number: " + a[i]);
        }
    }

    private static Map<String, Object> ok(Object data) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("ok", true);
        m.put("data", data);
        return m;
    }

    private static Map<String, Object> err(String code, String detail) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("ok", false);
        m.put("error", code);
        m.put("detail", detail);
        return m;
    }

    static class BridgeError extends RuntimeException {
        final String code;
        final String detail;
        BridgeError(String code, String detail) {
            super(code + ": " + detail);
            this.code = code;
            this.detail = detail;
        }
    }
}
