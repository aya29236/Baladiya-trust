// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

/// @title TuniSovereignLedger
/// @notice Anchors salted SHA-256 commitment hashes and allocation bounds.
/// @dev This contract is a commitment registry, NOT a zero-knowledge verifier.
///      It implements a minimal role-based access control layer: only holders
///      of ANCHOR_ROLE may anchor, and only DEFAULT_ADMIN_ROLE may grant or
///      revoke roles.  The deployer receives both roles in the constructor.
contract TuniSovereignLedger {
    bytes32 public constant DEFAULT_ADMIN_ROLE = 0x00;
    bytes32 public constant ANCHOR_ROLE = keccak256("ANCHOR_ROLE");

    struct AnchoredSettlement {
        bytes32 commitmentHash;
        string governorate;
        string agentThreadId;
        uint256 allocatedUnits;
        uint256 maxQuotaUnits;
        uint256 timestamp;
        address verifierAgent;
    }

    mapping(bytes32 => AnchoredSettlement) public settlements;
    bytes32[] public settlementHashes;
    mapping(bytes32 => mapping(address => bool)) private _roles;

    event SettlementAnchored(
        bytes32 indexed commitmentHash,
        string governorate,
        string agentThreadId,
        uint256 allocatedUnits,
        uint256 timestamp
    );
    event RoleGranted(bytes32 indexed role, address indexed account, address indexed sender);
    event RoleRevoked(bytes32 indexed role, address indexed account, address indexed sender);

    constructor() {
        _grantRole(DEFAULT_ADMIN_ROLE, msg.sender);
        _grantRole(ANCHOR_ROLE, msg.sender);
    }

    modifier onlyRole(bytes32 role) {
        require(hasRole(role, msg.sender), "AccessControl: account lacks role");
        _;
    }

    function hasRole(bytes32 role, address account) public view returns (bool) {
        return _roles[role][account];
    }

    function _grantRole(bytes32 role, address account) private {
        require(account != address(0), "AccessControl: zero account");
        if (!_roles[role][account]) {
            _roles[role][account] = true;
            emit RoleGranted(role, account, msg.sender);
        }
    }

    function grantRole(bytes32 role, address account) external onlyRole(DEFAULT_ADMIN_ROLE) {
        _grantRole(role, account);
    }

    function revokeRole(bytes32 role, address account) external onlyRole(DEFAULT_ADMIN_ROLE) {
        require(_roles[role][account], "AccessControl: account lacks role");
        _roles[role][account] = false;
        emit RoleRevoked(role, account, msg.sender);
    }

    function anchorSettlement(
        bytes32 _commitmentHash,
        string calldata _governorate,
        string calldata _agentThreadId,
        uint256 _allocatedUnits,
        uint256 _maxQuotaUnits
    ) external onlyRole(ANCHOR_ROLE) {
        require(_allocatedUnits <= _maxQuotaUnits, "Quota breach rejected by smart contract");
        require(settlements[_commitmentHash].timestamp == 0, "Commitment already anchored");

        settlements[_commitmentHash] = AnchoredSettlement({
            commitmentHash: _commitmentHash,
            governorate: _governorate,
            agentThreadId: _agentThreadId,
            allocatedUnits: _allocatedUnits,
            maxQuotaUnits: _maxQuotaUnits,
            timestamp: block.timestamp,
            verifierAgent: msg.sender
        });
        settlementHashes.push(_commitmentHash);
        emit SettlementAnchored(_commitmentHash, _governorate, _agentThreadId, _allocatedUnits, block.timestamp);
    }
}
