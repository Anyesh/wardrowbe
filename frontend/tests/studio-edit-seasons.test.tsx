import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import StudioEditorPage from "@/app/dashboard/outfits/new/page";

const patch = vi.hoisted(() => vi.fn());
const outfit = vi.hoisted(() => ({
  id: "o1",
  name: "Rain look",
  occasion: "casual",
  seasons: ["monsoon"],
  feedback: null,
  items: [
    {
      id: "i1",
      type: "shirt",
      name: "Shirt",
      thumbnail_url: null,
      image_url: null,
      primary_color: "blue",
    },
  ],
}));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn() }),
  useSearchParams: () => new URLSearchParams("edit=o1"),
}));
vi.mock("@/lib/hooks/use-outfits", () => ({
  useOutfit: () => ({
    data: outfit,
    isLoading: false,
    isError: false,
    error: null,
    refetch: vi.fn(),
  }),
}));
vi.mock("@/lib/hooks/use-items", () => ({
  useItems: () => ({ data: undefined }),
}));
vi.mock("@/lib/hooks/use-studio", () => ({
  useCreateStudioOutfit: () => ({ mutateAsync: vi.fn(), isPending: false }),
  usePatchOutfit: () => ({ mutateAsync: patch, isPending: false }),
  useSetOutfitPhoto: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useRemoveOutfitPhoto: () => ({ mutateAsync: vi.fn(), isPending: false }),
}));
vi.mock("@/lib/hooks/use-user", () => ({
  useUserToday: () => () => "2026-12-18",
}));
vi.mock("@/lib/hooks/use-features", () => ({ useAiUiEnabled: () => true }));
// The board draws with Konva, which jsdom cannot run; these tests are about the seasons.
vi.mock("@/components/studio/canvas-panel", () => ({ CanvasPanel: () => null }));
vi.mock("@/lib/studio/use-board-background-removal", () => ({
  useBoardBackgroundRemoval: () => ({ start: null, removing: [] }),
}));
vi.mock("@/components/shared/item-picker", () => ({ ItemPicker: () => null }));
vi.mock("@/components/shared/clone-to-lookbook-dialog", () => ({
  CloneToLookbookDialog: () => null,
}));

async function saveEdit() {
  fireEvent.click(screen.getByRole("button", { name: "new.saveChanges" }));
  await waitFor(() => expect(patch).toHaveBeenCalledTimes(1));
  return patch.mock.calls[0][0].payload;
}

beforeEach(() => {
  patch.mockReset();
  patch.mockResolvedValue({});
});

describe("Studio edit seasons", () => {
  it("leaves a stored season alone when the outfit is only renamed", async () => {
    render(<StudioEditorPage />);
    fireEvent.change(await screen.findByDisplayValue("Rain look"), {
      target: { value: "Monsoon look" },
    });

    const payload = await saveEdit();

    expect(payload.name).toBe("Monsoon look");
    expect(payload.seasons).toBeUndefined();
  });

  it("sends the seasons once the user picks one", async () => {
    render(<StudioEditorPage />);
    await screen.findByDisplayValue("Rain look");
    fireEvent.click(screen.getByRole("button", { name: "summer" }));

    const payload = await saveEdit();

    expect(payload.seasons).toEqual(["summer"]);
  });
});
