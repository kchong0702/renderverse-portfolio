type SiteConfig = {
  ezbotApiUrl: string;
  isChatbotEnabled: boolean;
  portfolioBucketUrl: string;
  portfolioUserId: string;
};

const site: Partial<SiteConfig> = await fetch("/config.json", {
  cache: "no-cache",
})
  .then((response) => (response.ok ? response.json() : {}))
  .catch(() => ({}));

export const CONFIG = {
  ezbotApiUrl: site.ezbotApiUrl ?? import.meta.env.VITE_EZBOT_API_URL,
  secretRoomPassword: import.meta.env.VITE_SECRET_ROOM_PASSWORD,
  isChatbotEnabled:
    site.isChatbotEnabled ?? import.meta.env.VITE_CHATBOT_ENABLED === "true",
  portfolioBucketUrl:
    site.portfolioBucketUrl ?? import.meta.env.VITE_PORTFOLIO_BUCKET_URL ?? "",
  portfolioUserId:
    site.portfolioUserId ?? import.meta.env.VITE_PORTFOLIO_USER_ID,
  languageStorageKey: "renderverse:lang",
};
