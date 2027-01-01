package isobarlogger.viewer

import android.app.Application
import isobarlogger.core.Api
import isobarlogger.core.Engine

/** Holds the engine: it lives as long as the process, whether the screen shows the app or not. */
class LoggerApp : Application() {
    lateinit var platform: AndroidPlatform
        private set
    lateinit var engine: Engine
        private set
    lateinit var api: Api
        private set

    override fun onCreate() {
        super.onCreate()
        platform = AndroidPlatform(this)
        engine = Engine(platform)
        api = Api(engine, platform, platform)
    }
}
