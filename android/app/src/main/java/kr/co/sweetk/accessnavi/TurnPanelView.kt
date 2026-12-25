package kr.co.sweetk.accessnavi

import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.Path
import android.graphics.RectF
import android.graphics.Typeface
import android.text.Layout
import android.text.StaticLayout
import android.text.TextPaint
import android.text.TextUtils
import android.view.View
import org.json.JSONObject
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt

/**
 * 큰 화살표 판 — 앱 지도 위쪽에 얹는 다음 안내 (앱 2.3.0).
 *
 * 웹 화면이 정한 내용을 그대로 그린다(판정은 웹 panState 가 한다).
 *   mapCmd {op:"turn", icon, big, sub, cls, dark, mini, fold, fs}
 *     · icon  그림 이름 — TurnIcons 참조
 *     · big   가장 큰 글자(거리·"지금"·할 일), sub 그 아래 설명
 *     · cls   num(거리) | act(지금 할 일) | msg(확인이 필요한 상태) — 글자 크기가 다르다
 *     · dark  검은 바탕(도는 곳을 지나쳤을 때)
 *     · mini  한 줄로 줄인 판, fold 이용자가 접은 것(누르면 펴진다)
 *     · fs    화면 글자 크기 배율(이용자가 고른 값)
 *   mapCmd {op:"turn_off"}  판을 숨긴다(안내를 끝냈을 때)
 *
 * 웹 지도에서는 같은 것을 웹 요소(#turnPan)로 띄운다. 크기 계산도 웹 CSS(.turnpan)와 같게 맞춘다.
 */
class TurnPanelView(context: Context) : View(context) {
    private val d = context.resources.displayMetrics.density
    private val fill = Paint(Paint.ANTI_ALIAS_FLAG)
    private val bigText = TextPaint(Paint.ANTI_ALIAS_FLAG).apply { color = Color.WHITE; typeface = Typeface.DEFAULT_BOLD; letterSpacing = -0.03f }
    private val subText = TextPaint(Paint.ANTI_ALIAS_FLAG).apply { color = Color.WHITE; typeface = Typeface.DEFAULT_BOLD; letterSpacing = -0.02f }
    private val rect = RectF()
    private val icons = TurnIcons()

    private var icon = "straight"
    private var big = ""
    private var sub = ""
    private var cls = "num"
    private var dark = false
    private var mini = false
    private var fs = 1f

    private var bigLayout: StaticLayout? = null
    private var subLayout: StaticLayout? = null
    private var iconPx = 0f
    private var padX = 0f
    private var gap = 0f

    /** 이용자가 접은 판인가 — 접힌 판만 누를 수 있다. 큰 판은 누름을 지도로 넘긴다. */
    var folded = false
        private set

    init { elevation = 6 * d; outlineProvider = object : android.view.ViewOutlineProvider() {
        override fun getOutline(view: View, outline: android.graphics.Outline) { outline.setRoundRect(0, 0, view.width, view.height, RADIUS_DP * d) }
    } }

    /** 화면이 보낸 내용으로 바꾼다. */
    fun update(c: JSONObject) {
        icon = c.optString("icon", "straight")
        big = c.optString("big"); sub = c.optString("sub"); cls = c.optString("cls", "num")
        dark = c.optBoolean("dark"); mini = c.optBoolean("mini"); folded = c.optBoolean("fold")
        fs = c.optDouble("fs", 1.0).toFloat().coerceIn(0.8f, 2f)
        contentDescription = big + (if (sub.isEmpty()) "" else ". $sub") + (if (folded) ". 누르면 크게 봅니다" else "")
        isClickable = folded; isFocusable = true
        importantForAccessibility = IMPORTANT_FOR_ACCESSIBILITY_YES
        requestLayout(); invalidate()
    }

    /** rem 은 화면 기본 글자(16)의 배수, vw 는 화면 폭의 % — 웹과 같은 식으로 작은 화면에서 줄인다. */
    private fun size(rem: Float, vw: Float, screenDp: Float) = min(rem * 16 * fs, vw * screenDp / 100) * d

    private fun layout(t: String, p: TextPaint, w: Int, spacing: Float, lines: Int) =
        StaticLayout.Builder.obtain(t, 0, t.length, p, max(1, w)).setAlignment(Layout.Alignment.ALIGN_NORMAL)
            .setLineSpacing(0f, spacing).setIncludePad(false).setMaxLines(lines).setEllipsize(TextUtils.TruncateAt.END).build()

    /** 띄어쓰기에서만 줄을 바꾼다 — 기본 줄바꿈은 한글 낱말 가운데를 끊는다("도 / 세요"). */
    private fun wrapWords(t: String, p: TextPaint, w: Int): String {
        val out = StringBuilder(); var line = ""
        for (word in t.split(' ')) {
            val next = if (line.isEmpty()) word else "$line $word"
            if (line.isNotEmpty() && p.measureText(next) > w) { out.append(line).append('\n'); line = word } else line = next
        }
        return out.append(line).toString()
    }

    override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) {
        val w = MeasureSpec.getSize(widthMeasureSpec)
        val screen = min(resources.configuration.screenWidthDp, resources.configuration.screenHeightDp).toFloat()
        padX = (if (mini) 16 else 20) * d; gap = (if (mini) 14 else 18) * d
        iconPx = (when { mini -> 44f; cls == "msg" -> (screen * 0.21f).coerceIn(72f, 92f); else -> (screen * 0.27f).coerceIn(88f, 116f) }) * d
        when {
            mini -> { bigText.textSize = size(1.7f, 7.4f, screen); subText.textSize = size(1.15f, 5f, screen) }
            cls == "msg" -> { bigText.textSize = size(1.75f, 7.6f, screen); subText.textSize = size(1.2f, 5.2f, screen) }
            cls == "num" -> { bigText.textSize = size(3.25f, 14f, screen); subText.textSize = size(1.5f, 6.2f, screen) }
            else -> { bigText.textSize = size(2.35f, 10.4f, screen); subText.textSize = size(1.5f, 6.2f, screen) }
        }
        val room = (w - padX * 2 - iconPx - gap).toInt()
        val h: Float
        if (mini) {
            val one = layout(big, bigText, room, 1f, 1); bigLayout = one
            val left = room - one.getLineWidth(0).roundToInt() - (10 * d).toInt()
            subLayout = if (sub.isEmpty() || cls == "msg" || left < 48 * d) null else layout(sub, subText, left, 1f, 1)
            h = max(64 * d, max(iconPx, one.height.toFloat()) + 16 * d)
        } else {
            bigLayout = layout(wrapWords(big, bigText, room), bigText, room, 0.85f, 2)
            subLayout = if (sub.isEmpty()) null else layout(wrapWords(sub, subText, room), subText, room, 0.9f, 2)
            val text = bigLayout!!.height + (subLayout?.let { it.height + 4 * d } ?: 0f)
            h = max(120 * d, max(iconPx, text) + 24 * d)
        }
        setMeasuredDimension(w, h.roundToInt())
    }

    override fun onDraw(canvas: Canvas) {
        val w = width.toFloat(); val h = height.toFloat()
        rect.set(0f, 0f, w, h)
        fill.color = if (dark) COLOR_DARK else COLOR_BLUE
        canvas.drawRoundRect(rect, RADIUS_DP * d, RADIUS_DP * d, fill)
        icons.draw(canvas, icon, padX, (h - iconPx) / 2, iconPx, Color.WHITE)
        val x = padX + iconPx + gap
        val b = bigLayout ?: return; val s = subLayout
        if (mini) {
            canvas.at(x, (h - b.height) / 2) { b.draw(this) }
            if (s != null) canvas.at(x + b.getLineWidth(0) + 10 * d, (h - b.height) / 2 + b.getLineBaseline(0) - s.getLineBaseline(0)) { s.draw(this) }
            return
        }
        var y = (h - b.height - (s?.let { it.height + 4 * d } ?: 0f)) / 2
        canvas.at(x, y) { b.draw(this) }
        y += b.height + 4 * d
        if (s != null) canvas.at(x, y) { s.draw(this) }
    }

    private inline fun Canvas.at(x: Float, y: Float, block: Canvas.() -> Unit) { val n = save(); translate(x, y); block(); restoreToCount(n) }

    companion object {
        private const val RADIUS_DP = 20f
        private val COLOR_BLUE = Color.parseColor("#1F2FE8")
        private val COLOR_DARK = Color.parseColor("#050507")
    }
}

/** 안내 그림 — 가로세로 100 칸에 그린다. 웹 화면의 그림(PAN_SVG)과 같은 모양이다. */
class TurnIcons {
    private val p = Paint(Paint.ANTI_ALIAS_FLAG)
    private val line = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.STROKE; strokeJoin = Paint.Join.ROUND }

    /** (x, y) 에 한 변 size 로 그린다. 모르는 이름이면 직진 화살표. */
    fun draw(canvas: Canvas, name: String, x: Float, y: Float, size: Float, color: Int) {
        val n = canvas.save()
        canvas.translate(x, y); canvas.scale(size / 100f, size / 100f)
        p.color = color; line.color = color
        if (name.endsWith("right")) { canvas.translate(100f, 0f); canvas.scale(-1f, 1f) }   // 오른쪽은 왼쪽 그림을 뒤집는다
        when (name) {
            "left", "right" -> arrow(canvas, path { moveTo(80f, 94f); lineTo(80f, 58f); quadTo(80f, 40f, 62f, 40f); lineTo(40f, 40f) }, 4f, 40f, 44f, 8f, 44f, 72f)
            "slight_left", "slight_right" -> arrow(canvas, path { moveTo(66f, 94f); lineTo(66f, 70f); quadTo(66f, 58f, 57f, 49f); lineTo(34f, 26f) }, 14f, 6f, 62f, 14f, 22f, 54f)
            "sharp_left", "sharp_right" -> arrow(canvas, path { moveTo(76f, 94f); lineTo(76f, 34f); quadTo(76f, 16f, 62f, 28f); lineTo(34f, 56f) }, 10f, 82f, 18f, 32f, 60f, 74f)
            "uturn" -> arrow(canvas, path { moveTo(78f, 94f); lineTo(78f, 42f); quadTo(78f, 18f, 55f, 18f); quadTo(32f, 18f, 32f, 42f); lineTo(32f, 56f) }, 32f, 92f, 4f, 52f, 60f, 52f)
            "warn" -> {
                val t = path { moveTo(50f, 8f); lineTo(96f, 90f); lineTo(4f, 90f); close() }
                p.color = YELLOW; canvas.drawPath(t, p); line.color = YELLOW; stroke(8f); canvas.drawPath(t, line)
                line.color = BLACK; stroke(11f); canvas.drawLine(50f, 36f, 50f, 62f, line); canvas.drawLine(50f, 76f, 50f, 77f, line)
            }
            "crossing" -> {
                canvas.drawCircle(50f, 14f, 10f, p); stroke(9f)
                canvas.drawPath(path { moveTo(50f, 28f); lineTo(50f, 54f); lineTo(36f, 74f); moveTo(50f, 54f); lineTo(64f, 74f); moveTo(34f, 40f); lineTo(66f, 40f) }, line)
                stroke(12f, Paint.Cap.BUTT)
                floatArrayOf(8f, 32f, 56f, 80f).forEach { canvas.drawLine(it, 88f, it + 15f, 88f, line) }
            }
            "find" -> {
                stroke(8f)
                for (i in 0 until 6) canvas.drawArc(24f, 24f, 76f, 76f, i * 60f, 30f, false, line)
                canvas.drawPath(path { moveTo(50f, 8f); lineTo(50f, 22f); moveTo(50f, 78f); lineTo(50f, 92f); moveTo(8f, 50f); lineTo(22f, 50f); moveTo(78f, 50f); lineTo(92f, 50f) }, line)
            }
            "elevator" -> {
                stroke(8f); canvas.drawRoundRect(18f, 8f, 82f, 92f, 6f, 6f, line)
                canvas.drawPath(path { moveTo(36f, 42f); lineTo(50f, 26f); lineTo(64f, 42f); moveTo(36f, 58f); lineTo(50f, 74f); lineTo(64f, 58f) }, line)
            }
            "ramp", "steep" -> {
                stroke(8f); canvas.drawPath(path { moveTo(6f, 84f); lineTo(94f, 84f); lineTo(94f, 34f); close(); moveTo(34f, 44f); lineTo(60f, 26f); lineTo(46f, 23f); moveTo(60f, 26f); lineTo(54f, 39f) }, line)
            }
            "steps", "curb" -> { stroke(8f); canvas.drawPath(path { moveTo(8f, 88f); lineTo(8f, 68f); lineTo(34f, 68f); lineTo(34f, 48f); lineTo(60f, 48f); lineTo(60f, 28f); lineTo(92f, 28f) }, line) }
            "subway" -> {
                stroke(8f); canvas.drawRoundRect(20f, 10f, 80f, 72f, 12f, 12f, line)
                canvas.drawPath(path { moveTo(20f, 46f); lineTo(80f, 46f); moveTo(30f, 90f); lineTo(40f, 72f); moveTo(70f, 90f); lineTo(60f, 72f) }, line)
                canvas.drawCircle(35f, 59f, 5f, p); canvas.drawCircle(65f, 59f, 5f, p)
            }
            "bus" -> {
                stroke(8f); canvas.drawRoundRect(14f, 14f, 86f, 76f, 10f, 10f, line); canvas.drawLine(14f, 48f, 86f, 48f, line)
                canvas.drawCircle(32f, 82f, 9f, p); canvas.drawCircle(68f, 82f, 9f, p)
            }
            "exit" -> { stroke(8f); canvas.drawPath(path { moveTo(46f, 12f); lineTo(16f, 12f); lineTo(16f, 88f); lineTo(46f, 88f); moveTo(40f, 50f); lineTo(90f, 50f); moveTo(72f, 32f); lineTo(90f, 50f); lineTo(72f, 68f) }, line) }
            "arrive" -> {
                stroke(8f)
                canvas.drawPath(path { moveTo(50f, 92f); cubicTo(40f, 74f, 20f, 62f, 20f, 38f); arcTo(20f, 8f, 80f, 68f, 180f, 180f, false); cubicTo(80f, 62f, 60f, 74f, 50f, 92f); close() }, line)
                canvas.drawCircle(50f, 38f, 11f, p)
            }
            else -> arrow(canvas, path { moveTo(50f, 94f); lineTo(50f, 36f) }, 50f, 4f, 82f, 44f, 18f, 44f)
        }
        canvas.restoreToCount(n)
    }

    private fun stroke(w: Float, cap: Paint.Cap = Paint.Cap.ROUND) { line.strokeWidth = w; line.strokeCap = cap }
    private inline fun path(b: Path.() -> Unit) = Path().apply(b)

    /** 굵은 화살표 — 줄기(stem)와 화살촉 세 점 */
    private fun arrow(canvas: Canvas, stem: Path, x1: Float, y1: Float, x2: Float, y2: Float, x3: Float, y3: Float) {
        stroke(22f, Paint.Cap.BUTT); canvas.drawPath(stem, line)
        canvas.drawPath(path { moveTo(x1, y1); lineTo(x2, y2); lineTo(x3, y3); close() }, p)
    }

    companion object {
        private val YELLOW = Color.parseColor("#FFC400")
        private val BLACK = Color.parseColor("#050507")
    }
}
