import { useState, useEffect, useCallback } from "react";
import { useUser, useAuth } from "@clerk/nextjs";
import { API_BASE } from "@/config/api";
import { TIER_CONFIG } from "./limits";

const defaultState = {
  questionsUsed: 0,
  pagesUsed: 0,
  tier: "anonymous",
  isAdmin: false,
  isPro: false,
};

export function useUsageTracker() {
  const { user, isSignedIn } = useUser();
  const { getToken } = useAuth();
  const [usage, setUsage] = useState(defaultState);

  useEffect(() => {
    let cancelled = false;

    const syncUsage = async () => {
      try {
        let res;
        if (isSignedIn && user?.id) {
          const token = await getToken().catch(() => null);
          const email =
            user?.primaryEmailAddress?.emailAddress ||
            user?.emailAddresses?.[0]?.emailAddress ||
            "";
          const headers = { "Content-Type": "application/json" };
          if (token) headers.Authorization = `Bearer ${token}`;

          res = await fetch(`${API_BASE}/auth/sync-user`, {
            method: "POST",
            headers,
            body: JSON.stringify({
              user_id: user.id,
              email,
              name: user.fullName || user.firstName || "Developer",
              provider: user.externalAccounts?.[0]?.provider || "google",
            }),
          });
        } else {
          res = await fetch(`${API_BASE}/usage`);
        }

        if (!res.ok || cancelled) return;
        const data = await res.json();
        if (!data || cancelled) return;

        const userData = data.user;
        const isAdmin = Boolean(
          userData &&
            (userData.tier === "admin_unrestricted" || userData.role === "admin")
        );
        const resolvedTier = isAdmin
          ? "admin_unrestricted"
          : userData?.tier && TIER_CONFIG[userData.tier]
          ? userData.tier
          : isSignedIn
          ? "sandbox"
          : "anonymous";

        setUsage({
          tier: resolvedTier,
          isAdmin,
          isPro: isAdmin || resolvedTier === "pro",
          pagesUsed: userData ? userData.pages_processed ?? 0 : data.pages_processed ?? 0,
          questionsUsed: userData ? userData.queries_made ?? 0 : data.queries_made ?? 0,
        });
      } catch (err) {
        console.error("Could not sync usage limits:", err);
      }
    };

    syncUsage();
    return () => {
      cancelled = true;
    };
  }, [isSignedIn, user, getToken]);

  const incrementQuestions = useCallback(() => {
    setUsage((prev) => ({ ...prev, questionsUsed: prev.questionsUsed + 1 }));
  }, []);

  const addPages = useCallback((count) => {
    setUsage((prev) => ({ ...prev, pagesUsed: prev.pagesUsed + count }));
  }, []);

  const simulateUpgrade = useCallback(() => {
    setUsage((prev) => ({ ...prev, tier: "pro", isPro: true }));
  }, []);

  const limits = TIER_CONFIG[usage.tier] || TIER_CONFIG.anonymous;
  const questionsLocked = !usage.isAdmin && usage.questionsUsed >= limits.questionCap;
  const pagesRemaining = usage.isAdmin
    ? Infinity
    : Math.max(0, limits.pageCap - usage.pagesUsed);

  return {
    ...usage,
    tierLabel: limits.label,
    fileCap: limits.fileCap,
    pageCap: limits.pageCap,
    pagesPerFileCap: limits.pagesPerFileCap,
    questionCap: limits.questionCap,
    fileSizeCapMb: limits.fileSizeCapMb,
    questionsLocked,
    pagesRemaining,
    incrementQuestions,
    addPages,
    simulateUpgrade,
  };
}
