import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { QueryClientProvider } from "@tanstack/react-query";
import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { NextIntlClientProvider } from "next-intl";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import OutfitDetailPage from "@/app/dashboard/outfits/[id]/page";
import { ItemDetailDialog } from "@/components/item-detail-dialog";
import { api } from "@/lib/api";
import { createQueryClient } from "@/lib/query-client";
import type { Item } from "@/lib/types";

vi.unmock("next-intl");
vi.mock("@/lib/api", async () => ({
  ...(await vi.importActual("@/lib/api")),
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() },
  setAccessToken: vi.fn(),
}));
vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() },
}));
vi.mock("@/lib/hooks/use-user", async () => ({
  ...(await vi.importActual("@/lib/hooks/use-user")),
  useUserToday: () => () => "2026-10-05",
}));
vi.mock("next/navigation", async () => ({
  ...(await vi.importActual("next/navigation")),
  useRouter: () => ({ push: vi.fn() }),
  useParams: () => ({ id: "o1" }),
}));

const wearToday = vi.hoisted(() => vi.fn());
const template = vi.hoisted(() => ({
  id: "o1",
  scheduled_for: null,
  replaces_outfit_id: null,
  source: "manual",
  occasion: "casual",
  name: "Weekend",
  items: [],
  feedback: null,
}));
vi.mock("@/lib/hooks/use-outfits", () => ({
  useOutfit: () => ({ data: template, isLoading: false }),
  useOutfits: () => ({ data: undefined }),
  useDeleteOutfit: () => ({ mutateAsync: vi.fn(), isPending: false }),
}));
vi.mock("@/components/item-usage", () => ({ ItemUsage: () => null }));
vi.mock("@/lib/hooks/use-studio", () => ({
  useWearToday: () => ({ mutateAsync: wearToday, isPending: false }),
}));
vi.mock("@/components/shared/lineage-card", () => ({
  LineageCard: () => null,
}));
vi.mock("@/components/shared/clone-to-lookbook-dialog", () => ({
  CloneToLookbookDialog: () => null,
}));

function catalog(namespace: string) {
  return JSON.parse(
    readFileSync(
      resolve(__dirname, "..", "messages", "en", `${namespace}.json`),
      "utf8",
    ),
  );
}
const namespaces = [
  "wardrobe",
  "outfits",
  "history",
  "constants",
  "common",
  "errors",
];
const messages = Object.fromEntries(namespaces.map((ns) => [ns, catalog(ns)]));
const itemLabels = messages.wardrobe.itemDetail.actions;
const outfitLabels = messages.outfits.detail;
const wornDate = messages.common.wornDate;

function Wrapper({ children }: { children: ReactNode }) {
  return (
    <QueryClientProvider client={createQueryClient(() => "error")}>
      <NextIntlClientProvider
        locale="en"
        messages={messages}
        onError={() => {}}
      >
        {children}
      </NextIntlClientProvider>
    </QueryClientProvider>
  );
}

const item = {
  id: "i1",
  type: "shirt",
  name: "Oxford",
  status: "ready",
  favorite: false,
  primary_color: "navy",
  colors: ["navy"],
  tags: { colors: ["navy"], primary_color: "navy" },
  images: [],
  image_url: "https://example.test/i1.jpg",
  thumbnail_url: "https://example.test/i1-thumb.jpg",
  wear_count: 0,
  wears_since_wash: 0,
  effective_wash_interval: 3,
} as unknown as Item;

function renderItem() {
  render(<ItemDetailDialog item={item} open onOpenChange={() => {}} />, {
    wrapper: Wrapper,
  });
}

function chooseDate(value: string) {
  const input = screen.getByLabelText(wornDate.label);
  fireEvent.change(input, { target: { value } });
  return input.closest("form") as HTMLFormElement;
}

beforeEach(() => {
  vi.mocked(api.get).mockReset();
  vi.mocked(api.get).mockResolvedValue([]);
  vi.mocked(api.post).mockReset();
  vi.mocked(api.post).mockResolvedValue(item);
  wearToday.mockReset();
  wearToday.mockResolvedValue({ id: "o2" });
});
vi.mock("@/components/outfits/outfit-photos", () => ({ OutfitPhotos: () => null }));

describe("logging an item wear on an earlier date", () => {
  it("sends the chosen date and offers no day after today", async () => {
    renderItem();
    fireEvent.click(
      screen.getByRole("button", { name: itemLabels.logEarlierWear }),
    );

    expect(screen.getByLabelText(wornDate.label)).toHaveAttribute(
      "max",
      "2026-10-05",
    );
    const form = chooseDate("2026-09-28");
    fireEvent.click(
      within(form).getByRole("button", { name: itemLabels.logWear }),
    );

    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith("/items/i1/wear", {
        worn_at: "2026-09-28",
        occasion: undefined,
      }),
    );
  });

  it("refuses a date after today before sending anything", () => {
    renderItem();
    fireEvent.click(
      screen.getByRole("button", { name: itemLabels.logEarlierWear }),
    );

    const form = chooseDate("2026-10-06");

    expect(within(form).getByRole("alert")).toHaveTextContent(wornDate.future);
    const submit = within(form).getByRole("button", {
      name: itemLabels.logWear,
    });
    expect(submit).toBeDisabled();
    fireEvent.submit(form);
    expect(api.post).not.toHaveBeenCalled();
  });

  it("closes the date picker when the dialog moves to another item", () => {
    const { rerender } = render(
      <ItemDetailDialog item={item} open onOpenChange={() => {}} />,
      { wrapper: Wrapper },
    );
    fireEvent.click(
      screen.getByRole("button", { name: itemLabels.logEarlierWear }),
    );
    chooseDate("2026-09-28");

    rerender(
      <ItemDetailDialog
        item={{ ...item, id: "i2" } as Item}
        open
        onOpenChange={() => {}}
      />,
    );

    expect(screen.queryByLabelText(wornDate.label)).not.toBeInTheDocument();
  });

  it("still logs today with one click", async () => {
    renderItem();

    fireEvent.click(screen.getByRole("button", { name: itemLabels.logWear }));

    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith("/items/i1/wear", {
        worn_at: undefined,
        occasion: undefined,
      }),
    );
  });
});

describe("wearing a lookbook outfit on an earlier date", () => {
  it("dates the wear on the chosen day", async () => {
    render(<OutfitDetailPage />, { wrapper: Wrapper });
    fireEvent.click(
      screen.getByRole("button", { name: outfitLabels.wornOnAnotherDay }),
    );

    expect(screen.getByLabelText(wornDate.label)).toHaveAttribute(
      "max",
      "2026-10-05",
    );
    const form = chooseDate("2026-09-28");
    fireEvent.click(
      within(form).getByRole("button", { name: outfitLabels.logWear }),
    );

    await waitFor(() =>
      expect(wearToday).toHaveBeenCalledWith({ scheduled_for: "2026-09-28" }),
    );
  });

  it("refuses a date after today", () => {
    render(<OutfitDetailPage />, { wrapper: Wrapper });
    fireEvent.click(
      screen.getByRole("button", { name: outfitLabels.wornOnAnotherDay }),
    );

    const form = chooseDate("2026-10-06");

    expect(within(form).getByRole("alert")).toHaveTextContent(wornDate.future);
    fireEvent.submit(form);
    expect(wearToday).not.toHaveBeenCalled();
  });
});
