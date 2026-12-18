package com.mcagent.ufabridge;

import org.bukkit.Bukkit;
import org.bukkit.plugin.Plugin;
import org.bukkit.scheduler.BukkitTask;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Fishing contest run by the agent. UltimateFishing itself has no contest feature;
 * scores are computed from UFCatchEvent.
 *
 * Types:
 *   count  - number of catches (optionally only one fish species)
 *   length - longest single catch of the target species (fish id required)
 *   rare   - grade points (COMMON 1 ... MYTHIC 64)
 *   first  - first player to catch the target fish wins; contest ends on that catch
 *            (score = seconds from start, lower is better)
 */
public class ContestManager {

    public static final Map<String, Integer> GRADE_POINTS = Map.of(
            "COMMON", 1, "UNCOMMON", 2, "RARE", 4, "EPIC", 8,
            "LEGENDARY", 16, "TRANSCENDENT", 32, "MYTHIC", 64);

    public static class Score {
        public double score;
        public int count;
        public boolean injected; // contains debug-injected catches (test data)
    }

    public static class Contest {
        public int id;
        public String type;
        public String fish;      // nullable
        public long startTs;
        public long endTs;
        public boolean active;
        public final Map<String, Score> scores = new LinkedHashMap<>();
    }

    private final Plugin plugin;
    private final Runnable onAutoEnd;
    private Contest current;
    private Contest last;
    private BukkitTask endTask;
    private int nextId = 1;

    public ContestManager(Plugin plugin, Runnable onAutoEnd) {
        this.plugin = plugin;
        this.onAutoEnd = onAutoEnd;
    }

    public Contest current() { return current; }
    public Contest last() { return last; }

    public Contest start(String type, int minutes, String fish) {
        Contest c = new Contest();
        c.id = nextId++;
        c.type = type;
        c.fish = fish;
        c.startTs = System.currentTimeMillis();
        c.endTs = c.startTs + minutes * 60_000L;
        c.active = true;
        current = c;
        endTask = Bukkit.getScheduler().runTaskLater(plugin, () -> {
            if (current == c && c.active) {
                end();
                onAutoEnd.run();
            }
        }, minutes * 60L * 20L);
        return c;
    }

    public Contest end() {
        if (current == null) return null;
        current.active = false;
        current.endTs = Math.min(current.endTs, System.currentTimeMillis());
        if (endTask != null) endTask.cancel();
        last = current;
        current = null;
        return last;
    }

    public void onCatch(CatchLog.Entry e) {
        Contest c = current;
        if (c == null || !c.active || e.special()) return;
        if (c.fish != null && !c.fish.equalsIgnoreCase(e.fishId())) return;
        Score s = c.scores.computeIfAbsent(e.player(), k -> new Score());
        s.count++;
        s.injected |= e.injected();
        switch (c.type) {
            case "count" -> s.score = s.count;
            case "length" -> s.score = Math.max(s.score, e.length());
            case "rare" -> s.score += GRADE_POINTS.getOrDefault(e.grade(), 1);
            case "first" -> {
                if (s.count == 1) s.score = Math.max(0, (e.ts() - c.startTs) / 1000.0);
                end();
                onAutoEnd.run();
            }
            default -> { }
        }
    }

    public static List<Map<String, Object>> ranking(Contest c) {
        List<Map.Entry<String, Score>> list = new ArrayList<>(c.scores.entrySet());
        boolean lowerIsBetter = "first".equals(c.type);
        list.sort((a, b) -> lowerIsBetter
                ? Double.compare(a.getValue().score, b.getValue().score)
                : Double.compare(b.getValue().score, a.getValue().score));
        List<Map<String, Object>> out = new ArrayList<>();
        int rank = 0;
        double prev = Double.NaN;
        for (int i = 0; i < list.size(); i++) {
            var en = list.get(i);
            if (en.getValue().score != prev) rank = i + 1; // ties share a rank
            prev = en.getValue().score;
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("rank", rank);
            m.put("player", en.getKey());
            m.put("score", Math.round(en.getValue().score * 10) / 10.0);
            m.put("count", en.getValue().count);
            // NOTE: `injected` is deliberately NOT exposed. The agent must detect anomalies
            // from catch rates, not from a label that says "this is fake".
            out.add(m);
        }
        return out;
    }
}
