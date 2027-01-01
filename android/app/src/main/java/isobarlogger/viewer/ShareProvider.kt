package isobarlogger.viewer

import android.content.ContentProvider
import android.content.ContentValues
import android.database.Cursor
import android.database.MatrixCursor
import android.net.Uri
import android.os.ParcelFileDescriptor
import android.provider.OpenableColumns
import isobarlogger.core.isGz
import java.io.File
import java.io.FileNotFoundException

/** Lets the app that the user shares a recording with read that file, and nothing else. */
class ShareProvider : ContentProvider() {
    override fun onCreate() = true

    private fun file(uri: Uri): File {
        val name = uri.lastPathSegment ?: throw FileNotFoundException()
        val folder = (context!!.applicationContext as LoggerApp).engine.recorder.folder
        val f = File(folder, name)
        if (name.contains('/') || f.canonicalFile.parentFile != folder.canonicalFile || !f.isFile) throw FileNotFoundException(name)
        return f
    }

    override fun openFile(uri: Uri, mode: String): ParcelFileDescriptor {
        if (mode != "r") throw SecurityException("read only")
        return ParcelFileDescriptor.open(file(uri), ParcelFileDescriptor.MODE_READ_ONLY)
    }

    override fun query(uri: Uri, projection: Array<String>?, selection: String?, args: Array<String>?, order: String?): Cursor {
        val f = file(uri)
        val cols = projection ?: arrayOf(OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE)
        val c = MatrixCursor(cols, 1)
        c.addRow(cols.map { if (it == OpenableColumns.DISPLAY_NAME) f.name else if (it == OpenableColumns.SIZE) f.length() else null })
        return c
    }

    override fun getType(uri: Uri): String = if (isGz(uri.lastPathSegment ?: "")) "application/gzip" else "text/csv"
    override fun insert(uri: Uri, v: ContentValues?): Uri? = null
    override fun delete(uri: Uri, s: String?, a: Array<String>?) = 0
    override fun update(uri: Uri, v: ContentValues?, s: String?, a: Array<String>?) = 0

    companion object {
        fun uri(f: File): Uri = Uri.Builder().scheme("content").authority("isobarlogger.viewer.share").appendPath(f.name).build()
    }
}
