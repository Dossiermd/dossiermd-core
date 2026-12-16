package com.dossiermd.ui

/**
 * The smallest decodable DICOM Part 10 file (8-bit, one sample per pixel): a 128-byte preamble, then
 * "DICM". The closed file-safety classifier (`FileSafety.kt`) requires the magic at offset 128;
 * `DicomDecoder` also accepts the preamble-less form, which is what the old per-test copies wrote.
 */
internal fun testDicomPart10(rows: Int, columns: Int, pixels: ByteArray): ByteArray {
    val bytes = java.io.ByteArrayOutputStream()
    fun u16(value: Int) { bytes.write(value and 255); bytes.write((value shr 8) and 255) }
    fun us(element: Int, value: Int) { u16(0x28); u16(element); bytes.write("US".toByteArray()); u16(2); u16(value) }
    bytes.write(ByteArray(128)); bytes.write("DICM".toByteArray())
    us(0x10, rows); us(0x11, columns); us(0x02, 1); us(0x100, 8)
    val pixelCount = rows * columns
    u16(0x7fe0); u16(0x10); bytes.write("OB".toByteArray()); u16(0)
    bytes.write(byteArrayOf((pixelCount and 255).toByte(), ((pixelCount shr 8) and 255).toByte(), 0, 0))
    bytes.write(pixels)
    return bytes.toByteArray()
}
