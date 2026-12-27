import Foundation
import Security

// The private signing key stays in the operator's login keychain.
let tag = Data("com.re8ch.merchant.operator.v1".utf8)
let query: [CFString: Any] = [
    kSecClass: kSecClassKey, kSecAttrKeyType: kSecAttrKeyTypeECSECPrimeRandom,
    kSecAttrApplicationTag: tag, kSecAttrKeyClass: kSecAttrKeyClassPrivate,
    kSecReturnRef: true,
]
var result: CFTypeRef?
let status = SecItemCopyMatching(query as CFDictionary, &result)
var error: Unmanaged<CFError>?
let key: SecKey
if status == errSecSuccess {
    key = result as! SecKey
} else if status == errSecItemNotFound && CommandLine.arguments.last == "enroll" {
    let attrs: [CFString: Any] = [
        kSecAttrKeyType: kSecAttrKeyTypeECSECPrimeRandom, kSecAttrKeySizeInBits: 256,
        kSecPrivateKeyAttrs: [kSecAttrIsPermanent: true, kSecAttrApplicationTag: tag,
            kSecAttrIsExtractable: false, kSecAttrLabel: "RE8CH Merchant Operator"]
    ]
    guard let created = SecKeyCreateRandomKey(attrs as CFDictionary, &error) else { exit(2) }
    key = created
} else {exit(3)}
if CommandLine.arguments.last == "enroll" {
    guard let pub = SecKeyCopyPublicKey(key), let bytes = SecKeyCopyExternalRepresentation(pub, &error) else {exit(4)}
    print((bytes as Data).base64EncodedString())
} else {
    guard let message = readLine(), message.range(of: "^merchant-v1:[AB]:[a-f0-9]{64}$",options:.regularExpression) != nil else {exit(5)}
    guard let signature = SecKeyCreateSignature(key,.ecdsaSignatureMessageX962SHA256,Data(message.utf8) as CFData,&error) else {exit(6)}
    print((signature as Data).base64EncodedString())
}
