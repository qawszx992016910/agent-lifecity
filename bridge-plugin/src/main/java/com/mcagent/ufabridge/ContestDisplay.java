package com.mcagent.ufabridge;

import org.bukkit.Bukkit;
import org.bukkit.ChatColor;
import org.bukkit.boss.BarColor;
import org.bukkit.boss.BarStyle;
import org.bukkit.boss.BossBar;
import org.bukkit.entity.Player;
import org.bukkit.event.EventHandler;
import org.bukkit.event.Listener;
import org.bukkit.event.player.PlayerJoinEvent;
import org.bukkit.plugin.Plugin;
import org.bukkit.scheduler.BukkitTask;

import java.util.List;
import java.util.Map;
import java.util.function.Function;

/**
 * In-game presentation of a contest:
 *  - a BossBar countdown with the current leader, updated every second, shown to everyone online
 *    (and to players who join mid-contest)
 *  - a result board at the end: top 3 for everyone, plus each other participant's own rank
 *    sent privately, e.g.  1.a  2.b  3.c  ...  7.Cakee_
 */
public class ContestDisplay implements Listener {

    private final Plugin plugin;
    private final ContestManager contests;
    private final Function<String, String> fishName;
    private final String prefix;
    private BossBar bar;
    private BukkitTask ticker;

    public ContestDisplay(Plugin plugin, ContestManager contests, Function<String, String> fishName, String prefix) {
        this.plugin = plugin;
        this.contests = contests;
        this.fishName = fishName;
        this.prefix = ChatColor.translateAlternateColorCodes('&', prefix);
    }

    static String typeLabel(ContestManager.Contest c, Function<String, String> fishName) {
        String fish = c.fish == null ? "" : fishName.apply(c.fish);
        return switch (c.type) {
            case "count" -> c.fish == null ? "數量賽" : fish + " 數量賽";
            case "length" -> fish + " 最長賽";
            case "rare" -> "稀有度積分賽";
            case "first" -> "最快釣到 " + fish;
            default -> c.type;
        };
    }

    static String unit(String type) {
        return switch (type) {
            case "count" -> " 條";
            case "length" -> " cm";
            case "rare" -> " 分";
            case "first" -> " 秒";
            default -> "";
        };
    }

    private static String fmtScore(double v) {
        return v == Math.floor(v) ? String.valueOf((long) v) : String.valueOf(v);
    }

    public void onStart(ContestManager.Contest c) {
        stopBar();
        bar = Bukkit.createBossBar("", BarColor.BLUE, BarStyle.SEGMENTED_10);
        for (Player p : Bukkit.getOnlinePlayers()) bar.addPlayer(p);
        bar.setVisible(true);
        update(c);
        ticker = Bukkit.getScheduler().runTaskTimer(plugin, () -> {
            ContestManager.Contest cur = contests.current();
            if (cur == null || cur.id != c.id) { stopBar(); return; }
            update(cur);
        }, 20L, 20L);
    }

    private void update(ContestManager.Contest c) {
        if (bar == null) return;
        long total = Math.max(1, c.endTs - c.startTs);
        long left = Math.max(0, c.endTs - System.currentTimeMillis());
        bar.setProgress(Math.min(1.0, Math.max(0.0, left / (double) total)));
        bar.setColor(left < 60_000 ? BarColor.RED : BarColor.BLUE);
        long s = left / 1000;
        String time = String.format("%02d:%02d", s / 60, s % 60);
        List<Map<String, Object>> rank = ContestManager.ranking(c);
        String leader = rank.isEmpty() ? "尚無成績"
                : "領先：" + rank.get(0).get("player") + " " + fmtScore((Double) rank.get(0).get("score")) + unit(c.type);
        bar.setTitle(ChatColor.AQUA + "🎣 " + typeLabel(c, fishName) + ChatColor.WHITE + "  剩餘 " + time
                + ChatColor.GRAY + "  ｜ " + ChatColor.YELLOW + leader);
    }

    /** Participants who were offline when the contest ended; they get the board when they come back. */
    private final java.util.Set<String> missedBoard = new java.util.HashSet<>();
    private ContestManager.Contest lastEnded;

    public void onEnd(ContestManager.Contest c) {
        stopBar();
        if (c == null) return;
        lastEnded = c;
        missedBoard.clear();
        for (Player p : Bukkit.getOnlinePlayers()) sendBoard(p, c, false);
        for (Map<String, Object> r : ContestManager.ranking(c)) {
            String name = (String) r.get("player");
            if (Bukkit.getPlayerExact(name) == null) missedBoard.add(name.toLowerCase(java.util.Locale.ROOT));
        }
    }

    /** Top 3 for everyone; anyone ranked 4+ also sees their own line, e.g. 1.a 2.b 3.c ⋯ 7.Cakee_ */
    private void sendBoard(Player p, ContestManager.Contest c, boolean late) {
        List<Map<String, Object>> rank = ContestManager.ranking(c);
        String u = unit(c.type);
        p.sendMessage(prefix + ChatColor.GOLD + "━━ 釣魚比賽（" + typeLabel(c, fishName) + "）結果 ━━"
                + (late ? ChatColor.GRAY + "（你離線時結束）" : ""));
        if (rank.isEmpty()) {
            p.sendMessage(prefix + ChatColor.GRAY + "沒有人有成績，本場流局。");
            return;
        }
        String[] medal = {"🥇", "🥈", "🥉"};
        Map<String, Object> mine = null;
        for (Map<String, Object> r : rank) {
            int rk = (Integer) r.get("rank");
            if (rk <= 3) {
                p.sendMessage(prefix + ChatColor.YELLOW + medal[rk - 1] + " " + rk + ". " + ChatColor.WHITE
                        + r.get("player") + ChatColor.GRAY + "  " + fmtScore((Double) r.get("score")) + u);
            } else if (p.getName().equalsIgnoreCase((String) r.get("player"))) {
                mine = r;
            }
        }
        if (mine != null) {
            p.sendMessage(prefix + ChatColor.GRAY + "   ⋯");
            p.sendMessage(prefix + ChatColor.AQUA + "   " + mine.get("rank") + ". " + p.getName()
                    + ChatColor.GRAY + "  " + fmtScore((Double) mine.get("score")) + u + "（你的名次）");
        }
        p.sendMessage(prefix + ChatColor.GRAY + "獎勵將由營運確認後發放；離線或背包滿的獎勵會自動補發。");
    }

    private void stopBar() {
        if (ticker != null) { ticker.cancel(); ticker = null; }
        if (bar != null) { bar.removeAll(); bar = null; }
    }

    @EventHandler
    public void onJoin(PlayerJoinEvent e) {
        Player p = e.getPlayer();
        if (bar != null) bar.addPlayer(p);
        // missed the result board? show it once, a moment after joining (within 1 hour of the end)
        if (lastEnded != null && missedBoard.remove(p.getName().toLowerCase(java.util.Locale.ROOT))
                && System.currentTimeMillis() - lastEnded.endTs < 3_600_000L) {
            ContestManager.Contest c = lastEnded;
            Bukkit.getScheduler().runTaskLater(plugin, () -> { if (p.isOnline()) sendBoard(p, c, true); }, 60L);
        }
    }

    public void shutdown() { stopBar(); }
}
