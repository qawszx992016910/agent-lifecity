package com.mcagent.ufabridge;

import java.util.*;

/**
 * TEST-ONLY simulated players for single-person testing (enabled only when allow-debug: true).
 *
 * Simulated players appear in `online`, can "catch" fish (feeding the catch log and contests),
 * and have a virtual inventory / balance / titles so reward delivery and read-back can be tested
 * end to end. They are kept in memory only and vanish on restart.
 *
 * The agent is NOT told which players are simulated (same as a mock environment in testing);
 * only `/ufa debug fake list` reveals it, and the agent's client cannot call debug commands.
 */
public class FakePlayers {

    public static class Fake {
        public final String name;
        public final UUID uuid;
        public int level;
        public String zone;            // nullable
        public int fishTotal;
        public int fishToday;
        public double catchesPerMinute; // 0 = manual only
        public final Map<String, Integer> inventory = new HashMap<>(); // item id -> count
        public final Set<String> titles = new HashSet<>();
        public double balance = 1000;
        public final Map<String, Integer> species = new TreeMap<>();

        Fake(String name, int level, String zone) {
            this.name = name;
            this.uuid = UUID.nameUUIDFromBytes(("ufa-fake:" + name).getBytes());
            this.level = level;
            this.zone = zone;
        }
    }

    private final Map<String, Fake> fakes = new LinkedHashMap<>();

    public Fake add(String name, int level, String zone) {
        Fake f = new Fake(name, level, zone);
        fakes.put(name.toLowerCase(Locale.ROOT), f);
        return f;
    }

    public boolean remove(String name) { return fakes.remove(name.toLowerCase(Locale.ROOT)) != null; }
    public void clear() { fakes.clear(); }
    public Fake get(String name) { return name == null ? null : fakes.get(name.toLowerCase(Locale.ROOT)); }
    public Collection<Fake> all() { return fakes.values(); }

    /** Inventory capacity for a simulated player: 36 slots worth, minus what they hold. */
    public static int capacity(Fake f, int maxStack) {
        int used = 0;
        for (int c : f.inventory.values()) used += c;
        return Math.max(0, 36 * maxStack - used);
    }
}
