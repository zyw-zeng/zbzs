package cn.zbzs.liveassistant

import android.content.Context
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.text.InputType
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.widget.ArrayAdapter
import android.widget.Button
import android.widget.CheckBox
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.Spinner
import android.widget.TextView

/** 新版界面的视觉令牌。 */
internal object Palette {
    val INK = 0xFF18233B.toInt()
    val MUTED = 0xFF63708A.toInt()
    val ACCENT = 0xFF536DFE.toInt()
    val ACCENT_END = 0xFF8878FF.toInt()
    val BACKGROUND = 0xFFF5F7FC.toInt()
    val SURFACE = 0xF2FFFFFF.toInt()
    val SURFACE_STRONG = 0xFFFFFFFF.toInt()
    val LINE = 0x1F536DFE.toInt()
    val SUCCESS = 0xFF1E9E78.toInt()
    val WARNING = 0xFFB7791F.toInt()
    val DANGER = 0xFFC94C62.toInt()
    val MUTED_TAB = 0xFF71809D.toInt()
}

internal fun Context.dp(value: Int): Int = (value * resources.displayMetrics.density).toInt()

private fun Context.rounded(fill: Int, radius: Int, border: Int? = null): GradientDrawable =
    GradientDrawable().apply {
        shape = GradientDrawable.RECTANGLE
        cornerRadius = dp(radius).toFloat()
        setColor(fill)
        if (border != null) setStroke(dp(1), border)
    }

private fun Context.gradientFill(start: Int, end: Int, radius: Int): GradientDrawable =
    GradientDrawable(GradientDrawable.Orientation.LEFT_RIGHT, intArrayOf(start, end)).apply {
        cornerRadius = dp(radius).toFloat()
    }

// ---------------------------------------------------------------- 容器

/** 新建一张毛玻璃卡片（不自动加入父布局）。 */
internal fun Context.cardView(strong: Boolean = false): LinearLayout = LinearLayout(this).apply {
    orientation = LinearLayout.VERTICAL
    background = rounded(if (strong) Palette.SURFACE_STRONG else Palette.SURFACE, 20, Palette.LINE)
    elevation = dp(2).toFloat()
    setPadding(dp(18), dp(16), dp(18), dp(16))
}

internal fun ViewGroup.card(strong: Boolean = false): LinearLayout = context.cardView(strong)

/** 新建卡片并挂到当前容器底部（带 14dp 间距）。 */
internal fun ViewGroup.section(strong: Boolean = false): LinearLayout =
    context.cardView(strong).also { card ->
        card.layoutParams = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT
        ).apply { topMargin = context.dp(12) }
        addView(card)
    }

internal fun ViewGroup.row(): LinearLayout = LinearLayout(context).apply {
    orientation = LinearLayout.HORIZONTAL
    gravity = Gravity.CENTER_VERTICAL
}

internal fun ViewGroup.gap(height: Int = 12) {
    addView(View(context).apply { layoutParams = LinearLayout.LayoutParams(0, context.dp(height)) })
}

// ---------------------------------------------------------------- 文本

internal fun ViewGroup.heading(text: CharSequence, size: Int = 22): TextView =
    textView(text, size.toFloat(), Palette.INK, Typeface.BOLD)

internal fun ViewGroup.muted(text: CharSequence, size: Float = 13.5f): TextView =
    textView(text, size, Palette.MUTED, Typeface.NORMAL)

internal fun ViewGroup.caption(text: CharSequence, color: Int = Palette.MUTED): TextView =
    textView(text, 12.5f, color, Typeface.NORMAL)

internal fun ViewGroup.textView(
    text: CharSequence,
    size: Float = 15f,
    color: Int = Palette.INK,
    style: Int = Typeface.NORMAL,
): TextView = TextView(context).apply {
    this.text = text
    setTextSize(TypedValue.COMPLEX_UNIT_SP, size)
    setTextColor(color)
    typeface = Typeface.create("sans-serif", style)
    setLineSpacing(context.dp(2).toFloat(), 1f)
    layoutParams = LinearLayout.LayoutParams(
        LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT
    ).apply { topMargin = context.dp(4) }
    addView(this)
}

/** 状态胶囊：白底彩字。 */
internal fun ViewGroup.pill(text: CharSequence, color: Int = Palette.SUCCESS): TextView =
    TextView(context).apply {
        this.text = text
        setTextSize(TypedValue.COMPLEX_UNIT_SP, 12.5f)
        setTextColor(color)
        typeface = Typeface.create("sans-serif", Typeface.BOLD)
        setPadding(context.dp(12), context.dp(6), context.dp(12), context.dp(6))
        background = context.rounded(0x142F6BEA, 14, 0x263567E8)
        layoutParams = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT
        ).apply { topMargin = context.dp(6) }
        addView(this)
    }

internal fun ViewGroup.divider() {
    addView(View(context).apply {
        setBackgroundColor(0x1A172033)
        layoutParams = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT, 1
        ).apply { topMargin = context.dp(12); bottomMargin = context.dp(4) }
    })
}

// ---------------------------------------------------------------- 输入

internal fun ViewGroup.field(
    label: String,
    value: String,
    placeholder: String,
    kind: Int = InputType.TYPE_CLASS_TEXT,
    lines: Int = 1,
): EditText {
    caption(label)
    return EditText(context).apply {
        setText(value)
        hint = placeholder
        inputType = kind
        minLines = lines
        maxLines = if (lines > 1) 12 else 1
        gravity = if (lines > 1) Gravity.TOP or Gravity.START else Gravity.CENTER_VERTICAL
        setTextSize(TypedValue.COMPLEX_UNIT_SP, 15f)
        setTextColor(Palette.INK)
        setHintTextColor(0x80667085.toInt())
        setPadding(context.dp(14), context.dp(11), context.dp(14), context.dp(11))
        background = context.rounded(0xFFFFFFFF.toInt(), 14, 0x2618233B)
        layoutParams = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT
        ).apply { topMargin = context.dp(6) }
        addView(this)
    }
}

internal fun ViewGroup.selector(values: List<String>, selected: Int): Spinner {
    val spinner = Spinner(context).apply {
        adapter = ArrayAdapter(context, android.R.layout.simple_spinner_dropdown_item, values)
        if (selected in values.indices) setSelection(selected)
        background = context.rounded(0xFFFFFFFF.toInt(), 14, 0x2618233B)
        layoutParams = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT, context.dp(50)
        ).apply { topMargin = context.dp(6) }
    }
    addView(spinner)
    return spinner
}

internal fun ViewGroup.checkbox(label: String, checked: Boolean, onChange: (Boolean) -> Unit): CheckBox =
    CheckBox(context).apply {
        text = label
        isChecked = checked
        setTextSize(TypedValue.COMPLEX_UNIT_SP, 14f)
        setTextColor(Palette.INK)
        setOnCheckedChangeListener { _, value -> onChange(value) }
        layoutParams = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT
        ).apply { topMargin = context.dp(4) }
        addView(this)
    }

// ---------------------------------------------------------------- 按钮

internal fun ViewGroup.button(
    label: String,
    primary: Boolean = true,
    danger: Boolean = false,
    enabled: Boolean = true,
    onClick: () -> Unit,
): Button = Button(context).apply {
    text = label
    isAllCaps = false
    setTextSize(TypedValue.COMPLEX_UNIT_SP, 15f)
    typeface = Typeface.create("sans-serif", Typeface.BOLD)
    setTextColor(
        when {
            primary -> 0xFFFFFFFF.toInt()
            danger -> Palette.DANGER
            else -> Palette.ACCENT
        }
    )
    background = when {
        danger -> context.rounded(0x14C45863, 14, 0x55C45863)
        primary -> context.gradientFill(Palette.ACCENT, Palette.ACCENT_END, 14)
        else -> context.rounded(0xFFFFFFFF.toInt(), 14, 0x2618233B)
    }
    isEnabled = enabled
    alpha = if (enabled) 1f else 0.45f
    minHeight = context.dp(50)
    setPadding(context.dp(16), 0, context.dp(16), 0)
    setOnClickListener { onClick() }
    layoutParams = LinearLayout.LayoutParams(
        LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT
    ).apply { topMargin = context.dp(10) }
}

internal fun ViewGroup.action(
    label: String,
    primary: Boolean = true,
    danger: Boolean = false,
    enabled: Boolean = true,
    onClick: () -> Unit,
): Button = button(label, primary, danger, enabled, onClick).also { addView(it) }

/** 一行里并排两个按钮。 */
internal fun ViewGroup.actionRow(vararg buttons: Button) {
    val container = row()
    buttons.forEachIndexed { index, button ->
        val params = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
        if (index > 0) params.marginStart = context.dp(8)
        button.layoutParams = params
        container.addView(button)
    }
    container.layoutParams = LinearLayout.LayoutParams(
        LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT
    ).apply { topMargin = context.dp(10) }
    addView(container)
}

// ---------------------------------------------------------------- 背景

/** 页面背景：底色 + 两处低透明度蓝紫光晕。 */
internal class AmbientBackdrop(private val baseColor: Int) : android.graphics.drawable.Drawable() {
    private val paint = android.graphics.Paint(android.graphics.Paint.ANTI_ALIAS_FLAG)

    override fun draw(canvas: android.graphics.Canvas) {
        canvas.drawColor(baseColor)
        glow(canvas, bounds.width() * 0.12f, bounds.height() * 0.05f, 0x265B7CFA)
        glow(canvas, bounds.width() * 0.98f, bounds.height() * 0.60f, 0x1A7B8FFF)
    }

    private fun glow(canvas: android.graphics.Canvas, cx: Float, cy: Float, color: Int) {
        val radius = maxOf(bounds.width(), bounds.height()) * 0.55f
        if (radius <= 0f) return
        paint.shader = android.graphics.RadialGradient(
            cx, cy, radius, intArrayOf(color, 0x00FFFFFF), null, android.graphics.Shader.TileMode.CLAMP
        )
        canvas.drawCircle(cx, cy, radius, paint)
        paint.shader = null
    }

    override fun setAlpha(alpha: Int) {
        paint.alpha = alpha
    }

    override fun setColorFilter(colorFilter: android.graphics.ColorFilter?) {
        paint.colorFilter = colorFilter
    }

    @Deprecated("Deprecated in Java")
    override fun getOpacity(): Int = android.graphics.PixelFormat.TRANSLUCENT
}
