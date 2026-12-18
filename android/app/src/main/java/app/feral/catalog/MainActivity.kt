package app.feral.catalog

import android.Manifest
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Intent
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.text.format.Formatter
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.FileProvider
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.File
import java.text.DateFormat
import java.util.Date

private val Ok = Color(0xFF4CD38A)
private val Bad = Color(0xFFFF6B6B)
private val Warn = Color(0xFFFFC857)
private val Dim = Color(0xFF9AA59F)
private val Mint = Color(0xFF73FFAA)

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContent {
            MaterialTheme(colorScheme = darkColorScheme(primary = Mint, onPrimary = Color.Black, background = Color(0xFF0E1110),
                surface = Color(0xFF0E1110), surfaceVariant = Color(0xFF1A1F1C))) {
                Surface(Modifier.fillMaxSize(), color = MaterialTheme.colorScheme.background) { Screen() }
            }
        }
    }
}

@Composable
private fun Screen() {
    val ctx = LocalContext.current
    val prefs = remember { Prefs(ctx) }
    val scope = rememberCoroutineScope()
    val state by RunState.state.collectAsStateWithLifecycle()
    val busy = state.mode == Mode.CHECKING || state.mode == Mode.RUNNING

    var network by remember { mutableStateOf(Net.describe(ctx)) }
    var stateInfo by remember { mutableStateOf<JSONObject?>(null) }
    var stateMsg by remember { mutableStateOf("") }
    var fileBusy by remember { mutableStateOf(false) }
    var showLog by remember { mutableStateOf<File?>(null) }
    var advanced by remember { mutableStateOf(false) }
    val last = remember(state.mode) { LastRun.read(ctx) }

    val notifPerm = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { }
    LaunchedEffect(Unit) {
        if (Build.VERSION.SDK_INT >= 33) notifPerm.launch(Manifest.permission.POST_NOTIFICATIONS)
    }

    // live network label
    DisposableEffect(Unit) {
        val cm = ctx.getSystemService(ConnectivityManager::class.java)
        val cb = object : ConnectivityManager.NetworkCallback() {
            override fun onAvailable(network: Network) { refreshNet() }
            override fun onLost(network: Network) { refreshNet() }
            override fun onCapabilitiesChanged(n: Network, c: NetworkCapabilities) { refreshNet() }
            fun refreshNet() { network = Net.describe(ctx) }
        }
        cm.registerDefaultNetworkCallback(cb)
        onDispose { cm.unregisterNetworkCallback(cb) }
    }

    suspend fun loadStateInfo() {
        val r = withContext(Dispatchers.IO) {
            runCatching {
                JSONObject(Engine.module().callAttr("state_info", Engine.home(ctx).path, Engine.configDir(ctx).path).toString())
            }
        }
        r.onSuccess { stateInfo = it }.onFailure { stateInfo = null; stateMsg = "Couldn't read state: ${it.message}" }
    }
    LaunchedEffect(state.mode) { if (!busy) loadStateInfo() }

    val importLauncher = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri: Uri? ->
        if (uri == null) return@rememberLauncherForActivityResult
        scope.launch {
            fileBusy = true
            stateMsg = "Importing state.db…"
            val r = withContext(Dispatchers.IO) {
                runCatching {
                    val tmp = File(ctx.cacheDir, "import-state.db")
                    ctx.contentResolver.openInputStream(uri)!!.use { input -> tmp.outputStream().use { input.copyTo(it) } }
                    try {
                        Engine.module().callAttr("import_state", Engine.home(ctx).path, Engine.configDir(ctx).path, tmp.path).toString()
                    } finally {
                        tmp.delete()
                    }
                }
            }
            r.onSuccess { stateMsg = "Imported. The next update uploads it to Drive." }
                .onFailure { stateMsg = "Import failed: ${it.message}" }
            loadStateInfo()
            fileBusy = false
        }
    }
    val exportLauncher = rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument("application/vnd.sqlite3")) { uri: Uri? ->
        if (uri == null) return@rememberLauncherForActivityResult
        scope.launch {
            fileBusy = true
            stateMsg = "Exporting state.db…"
            val r = withContext(Dispatchers.IO) {
                runCatching {
                    val tmp = File(ctx.cacheDir, "export-state.db").apply { delete() }
                    Engine.module().callAttr("export_state", Engine.home(ctx).path, Engine.configDir(ctx).path, tmp.path)
                    ctx.contentResolver.openOutputStream(uri, "w")!!.use { out -> tmp.inputStream().use { it.copyTo(out) } }
                    val size = tmp.length()
                    tmp.delete()
                    size
                }
            }
            stateMsg = r.fold({ "Exported ${Formatter.formatFileSize(ctx, it)}. Copy it to the PC and run: python -m catalog import-state --file <path>" },
                { "Export failed: ${it.message}" })
            fileBusy = false
        }
    }

    val hasLocal = stateInfo?.optBoolean("exists") == true
    val driveReady = BuildConfig.GDRIVE_REFRESH_TOKEN.isNotBlank()
    val canRun = !busy && !fileBusy && (hasLocal || driveReady)
    val listState = rememberLazyListState()
    LaunchedEffect(state.mode) { if (busy) listState.animateScrollToItem(0) }

    LazyColumn(
        Modifier.fillMaxSize().safeDrawingPadding().imePadding(),
        state = listState,
        contentPadding = androidx.compose.foundation.layout.PaddingValues(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        // ---- header: what this is and which network it's on
        item {
            Row(verticalAlignment = Alignment.Bottom) {
                Text("feral catalog", style = MaterialTheme.typography.headlineSmall, fontWeight = FontWeight.SemiBold,
                    modifier = Modifier.weight(1f))
                Text(BuildConfig.VERSION_NAME, color = Dim, fontSize = 12.sp)
            }
            Text("Network: $network", color = Dim, fontSize = 13.sp)
        }

        // ---- the one card that matters: status + the two actions
        item {
            Card(colors = CardDefaults.cardColors(containerColor = Color(0xFF15261D)), modifier = Modifier.fillMaxWidth()) {
                Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    StatusBlock(state, last)
                    Button(
                        onClick = { RunService.start(ctx, RunService.ACTION_QUICK) },
                        enabled = canRun,
                        modifier = Modifier.fillMaxWidth().height(56.dp),
                    ) {
                        Text(if (state.mode == Mode.RUNNING) "Updating…" else "Update now", fontSize = 18.sp, fontWeight = FontWeight.SemiBold)
                    }
                    OutlinedButton(
                        onClick = { RunService.start(ctx, RunService.ACTION_CHECK) },
                        enabled = !busy && !fileBusy,
                        modifier = Modifier.fillMaxWidth(),
                    ) { Text(if (state.mode == Mode.CHECKING) "Checking…" else "Check connection only") }
                    Text(
                        if (!hasLocal && !driveReady && stateInfo != null) "No catalog state on this phone: import one under Advanced."
                        else "Update checks the connection, finds anything new on the server and publishes it to the TVs. " +
                            "The storage server answers only on BDIX networks.",
                        color = if (!hasLocal && !driveReady && stateInfo != null) Warn else Dim, fontSize = 12.sp,
                    )
                }
            }
        }

        // ---- steps of the current or last run / check
        val showStages = state.mode == Mode.RUNNING || (state.mode == Mode.FINISHED && state.outcome?.kind == "run")
        if (showStages) item { Section("Steps") { state.stages.forEach { StageLine(it) } } }
        if (state.checks.isNotEmpty() && !showStages) item { Section("Connection checks") { state.checks.forEach { CheckLine(it) } } }

        // ---- log (live while running; full log file after)
        if (state.log.isNotEmpty() || last?.logFile != null) {
            item {
                Section(if (state.log.isNotEmpty()) "Log (latest ${state.log.size} lines)" else "Log") {
                    if (state.log.isNotEmpty()) LogBox(state.log)
                    val lf = (state.outcome?.logFile ?: last?.logFile)?.let(::File)?.takeIf { it.exists() }
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        if (lf != null) {
                            OutlinedButton(onClick = { showLog = lf }) { Text("Full log") }
                            OutlinedButton(onClick = { shareLog(ctx, lf) }) { Text("Share") }
                        }
                        if (state.log.isNotEmpty()) OutlinedButton(onClick = { copyText(ctx, state.log.joinToString("\n")) }) { Text("Copy") }
                    }
                }
            }
        }

        // ---- advanced: everything needed rarely, closed by default
        item {
            Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceVariant), modifier = Modifier.fillMaxWidth()) {
                Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    TextButton(onClick = { advanced = !advanced }, modifier = Modifier.fillMaxWidth()) {
                        Text("Advanced", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold, modifier = Modifier.weight(1f))
                        Text(if (advanced) "Hide" else "Show")
                    }
                    if (advanced) AdvancedPane(prefs, busy, fileBusy, canRun, stateInfo, stateMsg, driveReady,
                        onImport = { importLauncher.launch(arrayOf("*/*")) }, onExport = { exportLauncher.launch("state.db") })
                }
            }
        }
    }

    showLog?.let { f -> FullLogDialog(f) { showLog = null } }
}

/** Top of the main card: what is happening now, or how the last update went. */
@Composable
private fun StatusBlock(state: UiState, last: LastRun?) {
    when (state.mode) {
        Mode.RUNNING -> {
            val pct = (RunState.overallProgress(state) * 100).toInt()
            Text("Updating", fontWeight = FontWeight.SemiBold, fontSize = 20.sp)
            Row(verticalAlignment = Alignment.CenterVertically) {
                LinearProgressIndicator(progress = { pct / 100f }, modifier = Modifier.weight(1f).height(8.dp), color = Mint)
                Spacer(Modifier.width(10.dp))
                Text("$pct%", fontFamily = FontFamily.Monospace)
            }
            val cur = state.stages.lastOrNull { it.status == Status.RUNNING }
            Text(cur?.let { "Now: ${it.label}" + if (it.detail.isNotEmpty()) " · ${it.detail}" else "" } ?: "Starting…", fontSize = 13.sp)
            Elapsed(state)
        }
        Mode.CHECKING -> Text("Checking the connection…", fontWeight = FontWeight.SemiBold, fontSize = 20.sp)
        else -> {
            val o = state.outcome
            if (o != null) {
                val what = if (o.kind == "run") (if (o.ok) "Updated" else "Update failed") else (if (o.ok) "Connection OK" else "Connection problem")
                Text(what, color = if (o.ok) Ok else Bad, fontWeight = FontWeight.Bold, fontSize = 20.sp)
                Text(o.message, fontSize = 13.sp)
                Text("${fmtTime(o.finishedAt)} · took ${fmtDuration(o.finishedAt - o.startedAt)}", color = Dim, fontSize = 12.sp)
            } else if (last != null) {
                Text(if (last.ok) "Last update worked" else "Last update failed", color = if (last.ok) Ok else Bad,
                    fontWeight = FontWeight.Bold, fontSize = 20.sp)
                Text(last.message, fontSize = 13.sp)
                Text(fmtTime(last.finishedAt), color = Dim, fontSize = 12.sp)
            } else {
                Text("Ready", fontWeight = FontWeight.SemiBold, fontSize = 20.sp)
            }
        }
    }
}

@Composable
private fun AdvancedPane(
    prefs: Prefs, busy: Boolean, fileBusy: Boolean, canRun: Boolean, si: JSONObject?, stateMsg: String, driveReady: Boolean,
    onImport: () -> Unit, onExport: () -> Unit,
) {
    val ctx = LocalContext.current
    var publish by remember { mutableStateOf(prefs.publish) }
    var full by remember { mutableStateOf(prefs.fullCrawl) }
    var force by remember { mutableStateOf(prefs.forcePublish) }

    Text("Run with options", fontWeight = FontWeight.Medium)
    Text("“Update now” always uses: publish on, force off, full re-crawl off.", color = Dim, fontSize = 12.sp)
    Toggle("Publish to GitHub", "Off = dry run: everything except the publish", publish, !busy) { publish = it; prefs.publish = it }
    Toggle("Force publish", "Publish even if nothing changed", force, !busy) { force = it; prefs.forcePublish = it }
    Toggle("Full re-crawl", "Re-list every folder (much slower)", full, !busy) { full = it; prefs.fullCrawl = it }
    OutlinedButton(onClick = { RunService.start(ctx, RunService.ACTION_RUN) }, enabled = canRun, modifier = Modifier.fillMaxWidth()) {
        Text("Run with these options")
    }

    HorizontalDivider(Modifier.padding(vertical = 8.dp))
    Text("Catalog state", fontWeight = FontWeight.Medium)
    when {
        si == null -> Text(stateMsg.ifEmpty { "Loading…" }, color = Dim, fontSize = 13.sp)
        si.optBoolean("exists") -> {
            Label("On this phone", Formatter.formatFileSize(ctx, si.optLong("bytes")) + " · catalog v" + si.optInt("version"))
            Label("Files tracked", "%,d".format(si.optInt("files")))
        }
        driveReady -> Text("Kept on Google Drive between updates to save space; each update downloads it first (about 96 MB).",
            color = Dim, fontSize = 13.sp)
        else -> Text("No state yet. Import the PC's state.db (on the PC: python -m catalog export-state --file state.db).",
            color = Warn, fontSize = 13.sp)
    }
    if (si != null && stateMsg.isNotEmpty() && !stateMsg.startsWith("Couldn")) Text(stateMsg, color = Dim, fontSize = 12.sp)
    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        OutlinedButton(onClick = onImport, enabled = !busy && !fileBusy) { Text("Import…") }
        OutlinedButton(onClick = onExport, enabled = !busy && !fileBusy && si?.optBoolean("exists") == true) { Text("Export…") }
    }

    HorizontalDivider(Modifier.padding(vertical = 8.dp))
    var tmdb by remember { mutableStateOf(prefs.tmdbOverride) }
    var gh by remember { mutableStateOf(prefs.githubOverride) }
    var saved by remember { mutableStateOf(false) }
    Text("Tokens", fontWeight = FontWeight.Medium)
    Text("Built into this app. Fill these in only to override them.", color = Dim, fontSize = 12.sp)
    SecretField("TMDB token (blank = built-in)", tmdb) { tmdb = it; saved = false }
    SecretField("GitHub token (blank = built-in)", gh) { gh = it; saved = false }
    Row(verticalAlignment = Alignment.CenterVertically) {
        OutlinedButton(onClick = { prefs.tmdbToken = tmdb; prefs.githubToken = gh; saved = true }, enabled = !busy) { Text("Save tokens") }
        Spacer(Modifier.width(12.dp))
        if (saved) Text("Saved (encrypted on this phone)", color = Ok, fontSize = 12.sp)
    }
}

@Composable
private fun Section(title: String, content: @Composable () -> Unit) {
    Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceVariant), modifier = Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(title, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
            content()
        }
    }
}

@Composable
private fun Label(name: String, value: String) {
    Row {
        Text("$name: ", color = Dim, fontSize = 13.sp)
        Text(value, fontSize = 13.sp)
    }
}

@Composable
private fun SecretField(label: String, value: String, onChange: (String) -> Unit) {
    var show by remember { mutableStateOf(false) }
    OutlinedTextField(
        value = value, onValueChange = onChange, label = { Text(label) }, singleLine = true,
        visualTransformation = if (show) VisualTransformation.None else PasswordVisualTransformation(),
        trailingIcon = { TextButton(onClick = { show = !show }) { Text(if (show) "Hide" else "Show") } },
        modifier = Modifier.fillMaxWidth(),
    )
}

@Composable
private fun Toggle(title: String, sub: String, value: Boolean, enabled: Boolean, onChange: (Boolean) -> Unit) {
    Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.fillMaxWidth()) {
        Column(Modifier.weight(1f)) {
            Text(title)
            Text(sub, color = Dim, fontSize = 12.sp)
        }
        Switch(checked = value, onCheckedChange = onChange, enabled = enabled)
    }
}

@Composable
private fun Badge(text: String, color: Color) {
    Box(Modifier.background(color.copy(alpha = 0.18f), RoundedCornerShape(6.dp)).padding(horizontal = 6.dp, vertical = 2.dp)) {
        Text(text, color = color, fontSize = 11.sp, fontWeight = FontWeight.Bold, fontFamily = FontFamily.Monospace)
    }
}

@Composable
private fun CheckLine(c: CheckRow) {
    Row(verticalAlignment = Alignment.Top) {
        when (c.status) {
            "ok" -> Badge("  OK  ", Ok)
            "skip" -> Badge(" SKIP ", Dim)
            else -> Badge("FAILED", Bad)
        }
        Spacer(Modifier.width(8.dp))
        Column {
            Text(c.label, fontWeight = FontWeight.Medium, fontSize = 14.sp)
            Text(c.detail, color = Dim, fontSize = 12.sp)
        }
    }
}

@Composable
private fun StageLine(s: StageRow) {
    Row(verticalAlignment = Alignment.Top, modifier = Modifier.padding(vertical = 2.dp)) {
        when (s.status) {
            Status.WAITING -> Badge("WAIT", Dim)
            Status.RUNNING -> Badge(" RUN", Warn)
            Status.DONE -> Badge("DONE", Ok)
            Status.SKIPPED -> Badge("SKIP", Dim)
            Status.FAILED -> Badge("FAIL", Bad)
        }
        Spacer(Modifier.width(8.dp))
        Column(Modifier.weight(1f)) {
            Row {
                Text(s.label, fontSize = 14.sp, fontWeight = if (s.status == Status.RUNNING) FontWeight.SemiBold else FontWeight.Normal,
                    modifier = Modifier.weight(1f))
                if (s.startedAt > 0) {
                    val end = if (s.endedAt > 0) s.endedAt else System.currentTimeMillis()
                    Text(fmtDuration(end - s.startedAt), color = Dim, fontSize = 12.sp, fontFamily = FontFamily.Monospace)
                }
            }
            if (s.detail.isNotEmpty()) Text(s.detail, color = Dim, fontSize = 12.sp)
            if (s.status == Status.RUNNING && s.total > 0) {
                LinearProgressIndicator(progress = { (s.done.toFloat() / s.total).coerceIn(0f, 1f) },
                    modifier = Modifier.fillMaxWidth().padding(top = 3.dp).height(3.dp), color = Warn)
            }
        }
    }
}

@Composable
private fun Elapsed(state: UiState) {
    var now by remember { mutableStateOf(System.currentTimeMillis()) }
    LaunchedEffect(state.mode) {
        while (state.mode == Mode.RUNNING) { now = System.currentTimeMillis(); delay(1000) }
    }
    val end = state.outcome?.finishedAt ?: now
    Text("Elapsed ${fmtDuration(end - state.startedAt)}", color = Dim, fontSize = 12.sp)
}

@Composable
private fun LogBox(lines: List<String>) {
    val list = rememberLazyListState()
    LaunchedEffect(lines.size) { if (lines.isNotEmpty()) list.scrollToItem(lines.size - 1) }
    Box(Modifier.fillMaxWidth().height(320.dp).background(Color.Black, RoundedCornerShape(8.dp)).padding(8.dp)) {
        SelectionContainer {
            LazyColumn(state = list, modifier = Modifier.horizontalScroll(rememberScrollState())) {
                items(lines) { l ->
                    Text(l, fontFamily = FontFamily.Monospace, fontSize = 10.sp, softWrap = false, color = when {
                        " ERROR " in l -> Bad
                        " WARNING " in l -> Warn
                        else -> Color(0xFFCFD8D3)
                    })
                }
            }
        }
    }
}

@Composable
private fun FullLogDialog(f: File, onDismiss: () -> Unit) {
    var lines by remember { mutableStateOf<List<String>?>(null) }
    LaunchedEffect(f) { lines = withContext(Dispatchers.IO) { runCatching { f.readLines() }.getOrElse { listOf("Can't read ${f.name}: ${it.message}") } } }
    AlertDialog(
        onDismissRequest = onDismiss,
        confirmButton = { TextButton(onClick = onDismiss) { Text("Close") } },
        title = { Text(f.name, fontSize = 14.sp) },
        text = { lines?.let { LogBox(it) } ?: Text("Loading…") },
    )
}

private fun shareLog(ctx: android.content.Context, f: File) {
    val uri = FileProvider.getUriForFile(ctx, "app.feral.catalog.files", f)
    ctx.startActivity(Intent.createChooser(Intent(Intent.ACTION_SEND).apply {
        type = "text/plain"
        putExtra(Intent.EXTRA_STREAM, uri)
        putExtra(Intent.EXTRA_SUBJECT, "feral catalog ${f.name}")
        addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
    }, "Share log"))
}

private fun copyText(ctx: android.content.Context, text: String) {
    ctx.getSystemService(ClipboardManager::class.java).setPrimaryClip(ClipData.newPlainText("feral catalog log", text))
}

private fun fmtTime(ms: Long): String = DateFormat.getDateTimeInstance(DateFormat.MEDIUM, DateFormat.SHORT).format(Date(ms))

private fun fmtDuration(ms: Long): String {
    val s = (ms / 1000).coerceAtLeast(0)
    return if (s >= 3600) "%dh %02dm".format(s / 3600, (s % 3600) / 60) else "%dm %02ds".format(s / 60, s % 60)
}
