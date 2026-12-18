package com.mcagent.ufabridge;

import com.google.gson.Gson;

import java.io.BufferedReader;
import java.io.BufferedWriter;
import java.io.File;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.StandardOpenOption;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Deque;
import java.util.List;
import java.util.logging.Logger;

/** In-memory ring buffer of catches, mirrored to catches.jsonl so a restart keeps history. */
public class CatchLog {

    public record Entry(long ts, String player, String uuid, String fishId, String grade,
                        double length, String zone, boolean special, boolean injected) {}

    private static final Gson GSON = new Gson();

    private final Deque<Entry> entries = new ArrayDeque<>();
    private final int maxSize;
    private final File file;
    private final Logger log;

    public CatchLog(File dataFolder, int maxSize, Logger log) {
        this.maxSize = maxSize;
        this.file = new File(dataFolder, "catches.jsonl");
        this.log = log;
        load();
    }

    private void load() {
        if (!file.exists()) return;
        try (BufferedReader r = Files.newBufferedReader(file.toPath(), StandardCharsets.UTF_8)) {
            String line;
            while ((line = r.readLine()) != null) {
                if (line.isBlank()) continue;
                try {
                    Entry e = GSON.fromJson(line, Entry.class);
                    if (e.injected()) continue; // simulated test data does not survive a restart
                    push(e);
                } catch (Exception ignored) { /* skip corrupt line */ }
            }
        } catch (IOException e) {
            log.warning("Could not read catches.jsonl: " + e.getMessage());
        }
    }

    private void push(Entry e) {
        entries.addLast(e);
        while (entries.size() > maxSize) entries.removeFirst();
    }

    public synchronized void add(Entry e) {
        push(e);
        try (BufferedWriter w = Files.newBufferedWriter(file.toPath(), StandardCharsets.UTF_8,
                StandardOpenOption.CREATE, StandardOpenOption.APPEND)) {
            w.write(GSON.toJson(e));
            w.newLine();
        } catch (IOException ex) {
            log.warning("Could not append catches.jsonl: " + ex.getMessage());
        }
    }

    /** Entries newer than now - minutes, oldest first. */
    public synchronized List<Entry> since(int minutes) {
        long cutoff = System.currentTimeMillis() - minutes * 60_000L;
        List<Entry> out = new ArrayList<>();
        for (Entry e : entries) if (e.ts() >= cutoff) out.add(e);
        return out;
    }
}
