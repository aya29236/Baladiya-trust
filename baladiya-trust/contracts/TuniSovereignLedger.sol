// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

/// @title TuniSovereignLedger
/// @notice Anchors salted SHA-256 commitment hashes and allocation bounds.
/// @dev This contract is a commitment registry, NOT a zero-knowledge verifier.
contract TuniSovereignLedger {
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

    event SettlementAnchored(
        bytes32 indexed commitmentHash,
        string governorate,
        string agentThreadId,
        uint256 allocatedUnits,
        uint256 timestamp
    );

    function anchorSettlement(
        bytes32 _commitmentHash,
        string calldata _governorate,
        string calldata _agentThreadId,
        uint256 _allocatedUnits,
        uint256 _maxQuotaUnits
    ) external {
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
