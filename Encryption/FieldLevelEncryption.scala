/*
 * Field-Level Encryption with Bouncy Castle (Scala)
 * ------------------------------------------------
 * Companion code for the document
 * "Field-Level Encryption with PGP and Envelope Encryption".
 *
 * Scenario: Macy's encrypts `ssn` and `salary` in an employees table and sends it
 * to Citi. Only Citi can decrypt those fields.
 *
 *   Option 1 - PGP per field: a full PGP message (new AES key + RSA wrap) for every cell.
 *   Option 3 - Envelope encryption (recommended): one data key (DEK) per table, wrapped
 *              once with Citi's PGP key; every cell is encrypted with AES-256-GCM.
 *
 * Requirements: Scala 2.13 or 3, Java 11+
 *
 * sbt:
 *   libraryDependencies ++= Seq(
 *     "org.bouncycastle" % "bcprov-jdk18on" % "<latest>",
 *     "org.bouncycastle" % "bcpg-jdk18on"   % "<latest>"
 *   )
 *
 * Key files used by the demo (replace with your vault / key store):
 *   citi_pub.asc   - Citi's PGP public key   (held by Macy's)
 *   citi_priv.asc  - Citi's PGP private key  (held by Citi only)
 *   CITI_PGP_PASSPHRASE environment variable - Citi's private key passphrase
 */

import org.bouncycastle.bcpg.ArmoredOutputStream
import org.bouncycastle.jce.provider.BouncyCastleProvider
import org.bouncycastle.openpgp._
import org.bouncycastle.openpgp.operator.jcajce._

import java.io._
import java.nio.charset.StandardCharsets.{US_ASCII, UTF_8}
import java.nio.file.{Files, Path}
import java.security.{SecureRandom, Security}
import java.util.{Base64, Date}
import javax.crypto.Cipher
import javax.crypto.spec.{GCMParameterSpec, SecretKeySpec}
import scala.jdk.CollectionConverters._
import scala.util.Using

// ---------------------------------------------------------------------------
// Data model
// ---------------------------------------------------------------------------

case class Employee(empId: Long, name: String, ssn: String, salary: Long)

/** Encrypted row. `keyId` says which DEK was used (Option 3); unused in Option 1. */
case class EmployeeEnc(empId: Long, name: String, ssnEnc: String, salaryEnc: String, keyId: String = "")

// ---------------------------------------------------------------------------
// Provider registration - call once at startup
// ---------------------------------------------------------------------------

object BC {
  def init(): Unit =
    if (Security.getProvider(BouncyCastleProvider.PROVIDER_NAME) == null)
      Security.addProvider(new BouncyCastleProvider())
}

// ---------------------------------------------------------------------------
// PGP helper (bcpg) - used by both options
// ---------------------------------------------------------------------------

object Pgp {

  /** Load the recipient's public encryption key (e.g. citi_pub.asc). */
  def readPublicKey(in: InputStream): PGPPublicKey = {
    val rings = new PGPPublicKeyRingCollection(
      PGPUtil.getDecoderStream(in), new JcaKeyFingerprintCalculator())
    rings.asScala.flatMap(_.asScala)
      .find(k => k.isEncryptionKey && !k.isMasterKey)
      .getOrElse(throw new PGPException("No encryption key found"))
  }

  /** Load and unlock the private key ONCE - passphrase decryption is expensive. */
  def readPrivateKey(in: InputStream, pass: Array[Char]): PGPPrivateKey = {
    val rings = new PGPSecretKeyRingCollection(
      PGPUtil.getDecoderStream(in), new JcaKeyFingerprintCalculator())
    rings.asScala.flatMap(_.asScala)
      .find(k => k.getPublicKey.isEncryptionKey && !k.isMasterKey)
      .getOrElse(throw new PGPException("No encryption private key found"))
      .extractPrivateKey(new JcePBESecretKeyDecryptorBuilder().setProvider("BC").build(pass))
  }

  /**
   * PGP envelope: new AES-256 session key -> encrypt data + MDC integrity hash
   * -> wrap the session key with the recipient's RSA public key.
   * Returns an ASCII-armored message.
   */
  def encrypt(data: Array[Byte], key: PGPPublicKey): String = {
    val out = new ByteArrayOutputStream()
    Using.Manager { use =>
      val armor = use(new ArmoredOutputStream(out))
      val gen = new PGPEncryptedDataGenerator(
        new JcePGPDataEncryptorBuilder(PGPEncryptedData.AES_256)
          .setWithIntegrityPacket(true)
          .setSecureRandom(new SecureRandom())
          .setProvider("BC"))
      gen.addMethod(new JcePublicKeyKeyEncryptionMethodGenerator(key).setProvider("BC"))
      val enc = use(gen.open(armor, new Array[Byte](4096)))
      val lit = use(new PGPLiteralDataGenerator().open(
        enc, PGPLiteralData.BINARY, "", data.length.toLong, new Date()))
      lit.write(data)
    }.get // closes lit -> enc -> armor, in that order
    out.toString(US_ASCII)
  }

  /**
   * Reverse of encrypt: find our key ID -> RSA-unwrap the session key
   * -> AES-decrypt -> verify the MDC.
   */
  def decrypt(armored: String, priv: PGPPrivateKey): Array[Byte] = {
    val f = new JcaPGPObjectFactory(
      PGPUtil.getDecoderStream(new ByteArrayInputStream(armored.getBytes(US_ASCII))))
    val list = f.nextObject() match {
      case l: PGPEncryptedDataList => l
      case _                       => f.nextObject().asInstanceOf[PGPEncryptedDataList]
    }
    val pked = list.asScala.collectFirst {
      case p: PGPPublicKeyEncryptedData if p.getKeyID == priv.getKeyID => p
    }.getOrElse(throw new PGPException("No matching private key for this message"))

    val clear = pked.getDataStream(
      new JcePublicKeyDataDecryptorFactoryBuilder().setProvider("BC").build(priv))
    val msg = new JcaPGPObjectFactory(clear).nextObject() match {
      case c: PGPCompressedData => new JcaPGPObjectFactory(c.getDataStream).nextObject()
      case other                => other
    }
    val data = msg.asInstanceOf[PGPLiteralData].getInputStream.readAllBytes()
    if (!pked.isIntegrityProtected || !pked.verify())
      throw new PGPException("Integrity check failed")
    data
  }
}

// ---------------------------------------------------------------------------
// AES-256-GCM field encryption (bcprov) - Option 3
// ---------------------------------------------------------------------------

/**
 * Encrypts single field values with one data key (DEK).
 * Output = Base64(nonce[12] || ciphertext || tag[16]).
 * AAD = "empId|column" binds each value to its row and column.
 *
 * Create one instance per worker/partition and reuse it.
 */
class FieldCrypto(dek: Array[Byte]) {
  require(dek.length == 32, "DEK must be 256 bits")

  private val key = new SecretKeySpec(dek, "AES")
  private val rnd = new SecureRandom()

  private def aad(empId: Long, col: String): Array[Byte] = s"$empId|$col".getBytes(UTF_8)

  def encrypt(v: Any, empId: Long, col: String): String = {
    val nonce = new Array[Byte](12)
    rnd.nextBytes(nonce) // never reuse a nonce with the same DEK
    val c = Cipher.getInstance("AES/GCM/NoPadding", "BC")
    c.init(Cipher.ENCRYPT_MODE, key, new GCMParameterSpec(128, nonce))
    c.updateAAD(aad(empId, col))
    val ct = c.doFinal(v.toString.getBytes(UTF_8)) // ciphertext + 16-byte tag
    Base64.getEncoder.encodeToString(nonce ++ ct)
  }

  /** Throws javax.crypto.AEADBadTagException if the value was changed or moved. */
  def decrypt(b64: String, empId: Long, col: String): String = {
    val raw = Base64.getDecoder.decode(b64)
    val c = Cipher.getInstance("AES/GCM/NoPadding", "BC")
    c.init(Cipher.DECRYPT_MODE, key, new GCMParameterSpec(128, raw, 0, 12))
    c.updateAAD(aad(empId, col))
    new String(c.doFinal(raw, 12, raw.length - 12), UTF_8)
  }
}

object FieldCrypto {
  def newDek(): Array[Byte] = {
    val dek = new Array[Byte](32)
    new SecureRandom().nextBytes(dek)
    dek
  }
}

// ---------------------------------------------------------------------------
// Option 1: PGP per field
// ---------------------------------------------------------------------------

/** Macy's side: one full PGP envelope per cell. */
class Option1Encryptor(citiPub: PGPPublicKey) {
  private def enc(v: Any): String = Pgp.encrypt(v.toString.getBytes(UTF_8), citiPub)

  def encrypt(e: Employee): EmployeeEnc =
    EmployeeEnc(e.empId, e.name, enc(e.ssn), enc(e.salary))
}

/** Citi side: one RSA private-key operation per cell. */
class Option1Decryptor(citiPriv: PGPPrivateKey) {
  private def dec(ct: String): String = new String(Pgp.decrypt(ct, citiPriv), UTF_8)

  def decrypt(r: EmployeeEnc): Employee =
    Employee(r.empId, r.name, dec(r.ssnEnc), dec(r.salaryEnc).toLong)
}

// ---------------------------------------------------------------------------
// Option 3: Envelope encryption (recommended)
// ---------------------------------------------------------------------------

/** Macy's side. */
object Option3Macys {

  /**
   * One-time key setup: wrap the DEK with Citi's PGP public key.
   * Send the returned file to Citi over a separate channel from the data.
   * Keep the plain DEK in Macy's vault, never in the table.
   */
  def wrapDekForCiti(dek: Array[Byte], citiPub: PGPPublicKey, out: Path): Unit =
    Files.writeString(out, Pgp.encrypt(dek, citiPub))

  def encrypt(e: Employee, fc: FieldCrypto, keyId: String): EmployeeEnc =
    EmployeeEnc(e.empId, e.name,
      fc.encrypt(e.ssn, e.empId, "ssn"),
      fc.encrypt(e.salary, e.empId, "salary"),
      keyId)
}

/** Citi side. */
object Option3Citi {

  /** One-time: unwrap the DEK with Citi's private key - a single RSA operation. */
  def unwrapDek(wrappedFile: Path, citiPriv: PGPPrivateKey): Array[Byte] =
    Pgp.decrypt(Files.readString(wrappedFile), citiPriv)

  def decrypt(r: EmployeeEnc, fc: FieldCrypto): Employee =
    Employee(r.empId, r.name,
      fc.decrypt(r.ssnEnc, r.empId, "ssn"),
      fc.decrypt(r.salaryEnc, r.empId, "salary").toLong)
}

// ---------------------------------------------------------------------------
// Demo
// ---------------------------------------------------------------------------

object FieldLevelEncryptionDemo {

  def main(args: Array[String]): Unit = {
    BC.init()

    val employees = Seq(
      Employee(101, "Priya", "123-45-6789", 85000),
      Employee(102, "Raj",   "123-45-6789", 92000)
    )

    val citiPub  = Using.resource(new FileInputStream("citi_pub.asc"))(Pgp.readPublicKey)
    val pass     = sys.env.getOrElse("CITI_PGP_PASSPHRASE", "").toCharArray
    val citiPriv = Using.resource(new FileInputStream("citi_priv.asc"))(Pgp.readPrivateKey(_, pass))

    // ---- Option 1: PGP per field -----------------------------------------
    println("Option 1: PGP per field")
    val o1Enc = employees.map(new Option1Encryptor(citiPub).encrypt)
    o1Enc.foreach(r => println(s"  ${r.empId} ssnEnc=${r.ssnEnc.length} chars"))
    val o1Dec = o1Enc.map(new Option1Decryptor(citiPriv).decrypt)
    assert(o1Dec == employees)
    println("  decrypted OK (one RSA operation per cell)")

    // ---- Option 3: Envelope encryption -----------------------------------
    println("Option 3: Envelope encryption")
    val keyId   = "k2026-12"
    val wrapped = Path.of(s"dek_for_citi_$keyId.asc")

    // Macy's: once per table/load
    val dek = FieldCrypto.newDek()
    Option3Macys.wrapDekForCiti(dek, citiPub, wrapped)
    val macysFc = new FieldCrypto(dek)
    val o3Enc   = employees.map(Option3Macys.encrypt(_, macysFc, keyId))
    o3Enc.foreach(r => println(s"  ${r.empId} ssnEnc=${r.ssnEnc.length} chars keyId=${r.keyId}"))

    // Citi: unwrap once, then AES-GCM per cell
    val citiFc = new FieldCrypto(Option3Citi.unwrapDek(wrapped, citiPriv))
    val o3Dec  = o3Enc.map(Option3Citi.decrypt(_, citiFc))
    assert(o3Dec == employees)
    println("  decrypted OK (one RSA operation in total)")

    // Equal SSNs give different ciphertext in both options
    assert(o3Enc(0).ssnEnc != o3Enc(1).ssnEnc)

    // Tamper check: moving row 101's SSN into row 102 is rejected by the AAD
    val moved = o3Enc(1).copy(ssnEnc = o3Enc(0).ssnEnc)
    val rejected =
      try { Option3Citi.decrypt(moved, citiFc); false }
      catch { case _: javax.crypto.AEADBadTagException => true }
    println(s"  moved value rejected: $rejected")
  }
}
