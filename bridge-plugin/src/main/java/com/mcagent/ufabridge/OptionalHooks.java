package com.mcagent.ufabridge;

import com.forgeplugin.BlueprintUtil;
import com.forgeplugin.ForgePlugin;
import com.forgeplugin.model.ForgeRecipe;
import com.universaltitles.api.UniversalTitlesAPI;
import net.milkbowl.vault.economy.Economy;
import net.milkbowl.vault.economy.EconomyResponse;
import org.bukkit.Bukkit;
import org.bukkit.OfflinePlayer;
import org.bukkit.inventory.ItemStack;
import org.bukkit.plugin.RegisteredServiceProvider;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;

/**
 * Calls into optional plugins (ForgePlugin, UniversalTitles, Vault).
 * Each method is only invoked after checking the plugin is enabled, so a missing
 * plugin never causes NoClassDefFoundError.
 */
final class OptionalHooks {

    private OptionalHooks() {}

    static boolean enabled(String plugin) {
        return Bukkit.getPluginManager().isPluginEnabled(plugin);
    }

    // ───── ForgePlugin blueprints ─────

    static ItemStack blueprint(String recipeId) {
        ForgePlugin fp = ForgePlugin.getInstance();
        ForgeRecipe r = fp.getRecipeManager().getRecipe(recipeId);
        if (r == null) return null;
        return BlueprintUtil.createBlueprint(r, fp.getConfig(), fp.getUFHook());
    }

    static List<Map<String, Object>> blueprints() {
        List<Map<String, Object>> out = new ArrayList<>();
        for (ForgeRecipe r : ForgePlugin.getInstance().getRecipeManager().getAllRecipes()) {
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("id", "blueprint:" + r.getId());
            m.put("name", r.getDisplayName());
            m.put("grade", r.getGrade());
            out.add(m);
        }
        return out;
    }

    // ───── UniversalTitles ─────

    static boolean hasTitle(UUID uuid, String titleId) {
        return UniversalTitlesAPI.hasTitle(uuid, titleId);
    }

    static void unlockTitle(UUID uuid, String titleId) {
        UniversalTitlesAPI.unlockTitle(uuid, titleId);
    }

    // ───── Vault economy ─────

    static Economy economy() {
        RegisteredServiceProvider<Economy> rsp = Bukkit.getServicesManager().getRegistration(Economy.class);
        return rsp == null ? null : rsp.getProvider();
    }

    static double balance(OfflinePlayer p) {
        Economy e = economy();
        if (e == null) throw new IllegalStateException("no economy provider");
        return e.getBalance(p);
    }

    /** Deposit only. Returns error message or null on success. */
    static String deposit(OfflinePlayer p, double amount) {
        Economy e = economy();
        if (e == null) return "no economy provider";
        EconomyResponse r = e.depositPlayer(p, amount);
        return r.transactionSuccess() ? null : r.errorMessage;
    }
}
