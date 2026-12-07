// Tier 0: Anonymous Trial ($0, no sign-in)
export const ANON_MAX_FILES = 2;
export const ANON_MAX_TOTAL_PAGES = 20;
export const ANON_MAX_PAGES_PER_FILE = 15;
export const ANON_MAX_QUESTIONS = 15;
export const ANON_MAX_FILE_SIZE_MB = 25;

// Tier 1: Signed-in Free Sandbox ($0)
export const MAX_FILES = 5;
export const MAX_TOTAL_PAGES = 60;
export const MAX_PAGES_PER_FILE = 30;
export const MAX_QUESTIONS = 50;
export const MAX_FILE_SIZE_MB = 50;
export const SANDBOX_MAX_WORKSPACES = 1;

// Tier 2: Starter ($15/mo)
export const STARTER_PRICE_USD = 15;
export const STARTER_MAX_FILES = 10;
export const STARTER_MAX_TOTAL_PAGES = 1000;
export const STARTER_MAX_PAGES_PER_FILE = 150;
export const STARTER_MAX_QUESTIONS = 1000;
export const STARTER_MAX_WORKSPACES = 3;

// Tier 3: Pro Developer ($79/mo)
export const PRO_PRICE_USD = 79;
export const PRO_MAX_FILES = 20;
export const PRO_MAX_TOTAL_PAGES = 2000;
export const PRO_MAX_PAGES_PER_FILE = 300;
export const PRO_MAX_QUESTIONS = 100000;
export const PRO_MAX_WORKSPACES = 5;

export const TIER_CONFIG = {
  anonymous: {
    label: "Trial",
    fileCap: ANON_MAX_FILES,
    pageCap: ANON_MAX_TOTAL_PAGES,
    pagesPerFileCap: ANON_MAX_PAGES_PER_FILE,
    questionCap: ANON_MAX_QUESTIONS,
    fileSizeCapMb: ANON_MAX_FILE_SIZE_MB,
    workspacesCap: 1,
  },
  sandbox: {
    label: "Free Sandbox",
    fileCap: MAX_FILES,
    pageCap: MAX_TOTAL_PAGES,
    pagesPerFileCap: MAX_PAGES_PER_FILE,
    questionCap: MAX_QUESTIONS,
    fileSizeCapMb: MAX_FILE_SIZE_MB,
    workspacesCap: SANDBOX_MAX_WORKSPACES,
  },
  starter: {
    label: "Starter",
    fileCap: STARTER_MAX_FILES,
    pageCap: STARTER_MAX_TOTAL_PAGES,
    pagesPerFileCap: STARTER_MAX_PAGES_PER_FILE,
    questionCap: STARTER_MAX_QUESTIONS,
    fileSizeCapMb: MAX_FILE_SIZE_MB,
    workspacesCap: STARTER_MAX_WORKSPACES,
  },
  pro: {
    label: "Pro",
    fileCap: PRO_MAX_FILES,
    pageCap: PRO_MAX_TOTAL_PAGES,
    pagesPerFileCap: PRO_MAX_PAGES_PER_FILE,
    questionCap: PRO_MAX_QUESTIONS,
    fileSizeCapMb: MAX_FILE_SIZE_MB,
    workspacesCap: PRO_MAX_WORKSPACES,
  },
  admin_unrestricted: {
    label: "Admin",
    fileCap: Infinity,
    pageCap: Infinity,
    pagesPerFileCap: Infinity,
    questionCap: Infinity,
    fileSizeCapMb: Infinity,
    workspacesCap: Infinity,
  },
};

// Compatibility aliases
export const UPGRADE_PRICE_USD = STARTER_PRICE_USD;
export const EXPORT_PRICE_USD = 8;

export const CALENDLY_URL = "https://calendly.com/saransh-saini-ai/30min";
export const CONTACT_EMAIL = "saransh.saini.ai@gmail.com";

// Lemon Squeezy Hosted Checkout Links
export const LEMON_STARTER_URL = "https://saransh-saini.lemonsqueezy.com/checkout/buy/0b2f3c3c-105d-45b6-946f-d26f2c855266?discount=0";
export const LEMON_PRO_URL = "https://saransh-saini.lemonsqueezy.com/checkout/buy/39556ef0-fd5a-4d47-ab49-69c373eefed8?discount=0";
export const LEMON_EXPORT_URL = "https://saransh-saini.lemonsqueezy.com/checkout/buy/2debf4e4-8993-4311-b1cd-14726f679030?discount=0";