export function LoadingScreen({ message = 'Loading workspace...' }: { message?: string }) {
  return (
    <div className="flex min-h-screen flex-col items-center justify-center bg-slate-50 p-6">
      <div
        role="status"
        aria-label={message}
        className="h-8 w-8 animate-spin rounded-full border-3 border-indigo-600 border-t-transparent"
      />
      <p className="mt-3 text-sm font-medium text-slate-600">{message}</p>
    </div>
  )
}
