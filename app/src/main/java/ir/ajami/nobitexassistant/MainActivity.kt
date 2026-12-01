package ir.ajami.nobitexassistant

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.Request
import org.json.JSONObject
import java.net.URLEncoder
import java.util.concurrent.TimeUnit

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val prefs = getSharedPreferences("assistant_settings", MODE_PRIVATE)
        setContent {
            MaterialTheme {
                Surface(modifier = Modifier.fillMaxSize(), color = MaterialTheme.colorScheme.background) {
                    TradingAssistantScreen(
                        initialServer = prefs.getString("server", "") ?: "",
                        saveServer = { prefs.edit().putString("server", it).apply() }
                    )
                }
            }
        }
    }
}

private val httpClient = OkHttpClient.Builder()
    .connectTimeout(12, TimeUnit.SECONDS)
    .readTimeout(20, TimeUnit.SECONDS)
    .build()

@Composable
private fun TradingAssistantScreen(initialServer: String, saveServer: (String) -> Unit) {
    var server by rememberSaveable { mutableStateOf(initialServer) }
    var symbol by rememberSaveable { mutableStateOf("BTCIRT") }
    var timeframe by rememberSaveable { mutableStateOf("5") }
    var timeframeMenu by remember { mutableStateOf(false) }
    var result by remember { mutableStateOf<JSONObject?>(null) }
    var status by remember { mutableStateOf("برای دریافت تحلیل، نشانی سرور ایران را در تنظیمات وارد کن.") }
    var loading by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()

    Column(
        modifier = Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(18.dp),
        verticalArrangement = Arrangement.spacedBy(14.dp)
    ) {
        Text(
            text = "دستیار هوشمند ترید نوبیتکس",
            style = MaterialTheme.typography.headlineSmall,
            fontWeight = FontWeight.Bold,
            textAlign = TextAlign.Center,
            modifier = Modifier.fillMaxWidth()
        )
        Text(
            text = "تحلیل بازار و سیگنال‌دهی فارسی • بدون ثبت سفارش",
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.secondary,
            textAlign = TextAlign.Center,
            modifier = Modifier.fillMaxWidth()
        )

        Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceVariant)) {
            Column(Modifier.fillMaxWidth().padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("تحلیل یک ارز", fontWeight = FontWeight.Bold)
                OutlinedTextField(
                    value = symbol,
                    onValueChange = { symbol = it.uppercase().filter { ch -> ch.isLetterOrDigit() }.take(16) },
                    label = { Text("نماد بازار؛ مانند BTCIRT یا ETHUSDT") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth()
                )
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Column(modifier = Modifier.weight(1f)) {
                        Text("تایم‌فریم")
                        TextButton(onClick = { timeframeMenu = true }) {
                            Text(when (timeframe) {
                                "1" -> "۱ دقیقه"
                                "5" -> "۵ دقیقه"
                                "15" -> "۱۵ دقیقه"
                                "60" -> "۱ ساعت"
                                else -> "۴ ساعت"
                            })
                        }
                        DropdownMenu(expanded = timeframeMenu, onDismissRequest = { timeframeMenu = false }) {
                            listOf("1" to "۱ دقیقه", "5" to "۵ دقیقه", "15" to "۱۵ دقیقه", "60" to "۱ ساعت", "240" to "۴ ساعت").forEach { (value, label) ->
                                DropdownMenuItem(text = { Text(label) }, onClick = { timeframe = value; timeframeMenu = false })
                            }
                        }
                    }
                    Button(
                        enabled = !loading && symbol.length >= 5 && server.startsWith("https://"),
                        onClick = {
                            loading = true
                            result = null
                            status = "در حال دریافت داده و تحلیل…"
                            scope.launch {
                                try {
                                    val payload = withContext(Dispatchers.IO) {
                                        val cleanServer = server.trim().trimEnd('/')
                                        val encoded = URLEncoder.encode(symbol, "UTF-8")
                                        val url = "$cleanServer/signal/$encoded?timeframe=$timeframe"
                                        val request = Request.Builder().url(url).get().build()
                                        httpClient.newCall(request).execute().use { response ->
                                            val body = response.body?.string().orEmpty()
                                            if (!response.isSuccessful) error("خطای سرور (${response.code}): $body")
                                            JSONObject(body)
                                        }
                                    }
                                    result = payload
                                    status = "تحلیل دریافت شد."
                                } catch (e: Exception) {
                                    status = "اتصال ناموفق: ${e.message ?: "خطای نامشخص"}"
                                } finally {
                                    loading = false
                                }
                            }
                        },
                        modifier = Modifier.weight(1f).padding(top = 18.dp)
                    ) { Text(if (loading) "در حال تحلیل…" else "تحلیل و دریافت سیگنال") }
                }
            }
        }

        Card {
            Column(Modifier.fillMaxWidth().padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("وضعیت تحلیل", fontWeight = FontWeight.Bold)
                Text(status)
                result?.let { data ->
                    val indicators = data.optJSONObject("indicators")
                    Spacer(Modifier.height(4.dp))
                    Text("نماد: ${data.optString("symbol", symbol)}")
                    Text("نتیجه: ${data.optString("signal", data.optString("message", "نامشخص"))}", fontWeight = FontWeight.Bold)
                    Text("امتیاز الگوریتم: ${data.optString("score", "—")} از ۱۰۰")
                    Text("قیمت آخرین کندل: ${data.optString("last_close", "—")}")
                    if (indicators != null) {
                        Spacer(Modifier.height(4.dp))
                        Text("شاخص‌های تکنیکال", fontWeight = FontWeight.Bold)
                        Text("RSI: ${indicators.optString("rsi_14", "—")}")
                        Text("MACD: ${indicators.optString("macd_histogram", "—")}")
                        Text("EMA ۹: ${indicators.optString("ema_9", "—")}")
                        Text("EMA ۲۱: ${indicators.optString("ema_21", "—")}")
                        Text("EMA ۵۰: ${indicators.optString("ema_50", "—")}")
                        Text("UT Bot: ${indicators.optString("ut_bot", "—")}")
                        Text("نسبت حجم به میانگین: ${indicators.optString("volume_ratio", "—")} برابر")
                    }
                    val plan = data.optJSONObject("trade_plan")
                    if (plan != null) {
                        Spacer(Modifier.height(4.dp))
                        Text("سطوح محاسباتی احتمالی", fontWeight = FontWeight.Bold)
                        Text("ورود مرجع: ${plan.optString("entry_reference")}")
                        Text("حد ضرر: ${plan.optString("stop_loss")}")
                        Text("هدف اول: ${plan.optString("take_profit_1")}")
                        Text("هدف دوم: ${plan.optString("take_profit_2")}")
                    }
                    val reasons = data.optJSONArray("reasons")
                    if (reasons != null && reasons.length() > 0) {
                        Spacer(Modifier.height(4.dp))
                        Text("دلایل تحلیل", fontWeight = FontWeight.Bold)
                        for (i in 0 until reasons.length()) Text("• ${reasons.optString(i)}")
                    }
                }
            }
        }

        Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceVariant)) {
            Column(Modifier.fillMaxWidth().padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("تنظیم اتصال به سرور", fontWeight = FontWeight.Bold)
                OutlinedTextField(
                    value = server,
                    onValueChange = { server = it.trim() },
                    label = { Text("آدرس HTTPS سرور ایران") },
                    placeholder = { Text("https://your-server-domain.ir") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth()
                )
                Button(
                    onClick = { saveServer(server); status = "نشانی سرور ذخیره شد." },
                    enabled = server.startsWith("https://"),
                    modifier = Modifier.fillMaxWidth()
                ) { Text("ذخیره نشانی سرور") }
                Text("تا زمان راه‌اندازی سرور، این قسمت را با نشانی نمونه پر نکن. برنامه فقط داده تحلیلی می‌خواند و سفارش ثبت نمی‌کند.", style = MaterialTheme.typography.bodySmall)
            }
        }
        Text(
            "هشدار: سیگنال‌ها احتمالی‌اند و سود را تضمین نمی‌کنند. پیش از هر تصمیم، قیمت لحظه‌ای، کارمزد و نقدشوندگی را در نوبیتکس بررسی کن.",
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.error,
            textAlign = TextAlign.Center,
            modifier = Modifier.fillMaxWidth()
        )
    }
}
