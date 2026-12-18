package app.feral.catalog

import android.content.Context

/** The last update's result, kept across app restarts so the main card can say how it went. */
data class LastRun(val ok: Boolean, val message: String, val finishedAt: Long, val logFile: String?) {
    companion object {
        private const val FILE = "last_run"

        fun read(ctx: Context): LastRun? {
            val sp = ctx.getSharedPreferences(FILE, Context.MODE_PRIVATE)
            val at = sp.getLong("finished_at", 0)
            if (at == 0L) return null
            return LastRun(sp.getBoolean("ok", false), sp.getString("message", "").orEmpty(), at, sp.getString("log_file", null))
        }

        fun save(ctx: Context, o: Outcome) {
            ctx.getSharedPreferences(FILE, Context.MODE_PRIVATE).edit()
                .putBoolean("ok", o.ok).putString("message", o.message).putLong("finished_at", o.finishedAt)
                .putString("log_file", o.logFile).apply()
        }
    }
}
