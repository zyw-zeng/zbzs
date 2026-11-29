package cn.zbzs.liveassistant

internal fun passwordChangeInputProblem(current: String, replacement: String, confirmation: String): String? = when {
    current.codePointCount(0, current.length) !in 1..300 -> "请输入 1 至 300 个字符的当前密码。"
    replacement.codePointCount(0, replacement.length) !in 12..300 || replacement.isBlank() ->
        "新密码需为 12 至 300 个字符，且不能全为空白。"
    replacement == current -> "新密码须与当前密码不同。"
    replacement != confirmation -> "两次输入的新密码不一致。"
    else -> null
}

internal enum class PasswordChangeFailure(val message: String, val checkLogin: Boolean = false) {
    INCORRECT("当前密码不正确。"),
    UNCHANGED("新密码须与当前密码不同。"),
    LOGIN("本次登录状态需要核对，请重新确认后提交。", checkLogin = true),
    UNKNOWN("修改结果待核对。请勿重复提交，必要时用新密码重新登录。", checkLogin = true),
    REJECTED("暂时无法修改密码，请核对后重试。"),
}

internal fun passwordChangeFailure(httpStatus: Int?, code: String): PasswordChangeFailure = when {
    httpStatus == 422 && code == "current_password_incorrect" -> PasswordChangeFailure.INCORRECT
    httpStatus == 422 && code == "password_unchanged" -> PasswordChangeFailure.UNCHANGED
    httpStatus == 401 -> PasswordChangeFailure.LOGIN
    httpStatus == null || httpStatus == 408 || httpStatus in 500..599 -> PasswordChangeFailure.UNKNOWN
    else -> PasswordChangeFailure.REJECTED
}

internal fun <T : Any> passwordChangeMaySignOut(original: T, current: T?, hasCredentials: Boolean): Boolean =
    current === original || current == null && !hasCredentials
