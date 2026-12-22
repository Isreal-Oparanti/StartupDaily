import { ReviewItem } from "@/components/review/review-item";

export const metadata = { title: "Review · Startup Daily Studio" };

export default async function ReviewItemPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <ReviewItem id={id} />;
}
