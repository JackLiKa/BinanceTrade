package com.binancetrade.panel

/** 构建期注入的常量：由 build.sh 从 .env 生成，避免把地址写死在代码里。 */
object BuildConfig {
    const val SERVER_URL: String = "https://bt.jacklika.com"
    const val VERSION_CODE: Int = 17
    const val VERSION_NAME: String = "0.6.1"
}
